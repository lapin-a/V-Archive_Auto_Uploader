"""DJMAX RESPECT V 신기록 → V-Archive 등록 → Discord 알림.

  python main.py                      감시 시작
  python main.py --dry-run            등록 없이 감시 (Discord 알림은 [테스트]로 전송)
  python main.py --capture new_record 뱃지 이미지 저장 (max_combo도 동일)
  python main.py --check              지금 화면을 어떻게 읽는지 확인 (전송 없음)
  python main.py --check --image a.png  저장된 스크린샷으로 확인
"""

import argparse
import json
import logging
import logging.handlers
import os
import shutil
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
import pytesseract

import services
import vision
from services import Archive, Client, ServiceError, SongDB

ROOT = Path(__file__).resolve().parent
log = logging.getLogger("addon")

POLL_SEC = 1.0
READ_INTERVAL_SEC = 0.7
READ_ATTEMPTS = 10
SAME_RESULT_SEC = 60  # 한 곡보다 짧은 시간 안에 같은 결과가 또 보이면 같은 화면으로 봅니다.


def load_config() -> dict:
    path = ROOT / "config.toml"
    if not path.exists():
        raise ServiceError("config.toml이 없습니다. config.example.toml을 복사해 값을 채우세요.")
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as e:
        raise ServiceError(f"config.toml 문법 오류: {e}") from None
    if not config.get("client_exe"):
        raise ServiceError("config.toml의 client_exe를 채우세요.")
    if not (config.get("nickname") or config.get("lookup_token")):
        raise ServiceError("config.toml의 nickname 또는 lookup_token을 채우세요. (기존 기록 비교용)")
    if not config.get("discord_webhook_url", "").startswith("https://"):
        raise ServiceError("config.toml의 discord_webhook_url을 채우세요.")
    if config.setdefault("judge", "NM") not in ("NM", "HD", "MX"):
        raise ServiceError("config.toml의 judge는 NM, HD, MX 중 하나여야 합니다.")
    return config


def setup_tesseract() -> None:
    default = Path(os.environ.get("ProgramFiles", "")) / "Tesseract-OCR" / "tesseract.exe"
    if not shutil.which("tesseract") and default.is_file():
        pytesseract.pytesseract.tesseract_cmd = str(default)
    try:
        languages = pytesseract.get_languages()
    except Exception:
        raise ServiceError("Tesseract-OCR이 설치돼 있지 않습니다. README를 참고하세요.") from None
    if missing := {"eng", "kor"} - set(languages):
        raise ServiceError(f"Tesseract 언어팩이 없습니다: {', '.join(sorted(missing))}")


class Addon:
    def __init__(self, config: dict, songs: SongDB, archive: Archive,
                 templates: vision.Templates, dry_run: bool = False):
        self.config = config
        self.songs = songs
        self.archive = archive
        self.templates = templates
        self.dry_run = dry_run
        self.threshold = config.get("badge_threshold", 0.8)
        self.armed = True
        self.absent = 0
        self.last: tuple[vision.Reading, float] | None = None

    def visible(self, frame: np.ndarray) -> bool:
        return self.templates.score(frame, vision.NEW_RECORD) >= self.threshold

    def step(self, grab) -> None:
        """화면을 한 번 확인합니다. 뱃지가 사라졌다가 다시 떠야 새 기록으로 봅니다."""
        frame = grab()
        if frame is None:
            return
        if not self.visible(frame):
            self.absent += 1
            if self.absent >= 2:
                self.armed = True
            return
        self.absent = 0
        if not self.armed:
            return
        self.armed = False
        log.info("NEW RECORD 감지")
        reading, stable = self.read_stable(grab)
        now = time.monotonic()
        if self.last and self.last[0] == reading and now - self.last[1] < SAME_RESULT_SEC:
            return
        self.last = (reading, now)
        self.handle(reading, stable)

    def read_stable(self, grab) -> tuple[vision.Reading, bool]:
        """점수가 올라가는 연출 중의 값을 피하려고, 연속 두 번 같은 결과를 기다립니다."""
        previous = None
        reading = vision.Reading("", None, None, None, False)
        for _ in range(READ_ATTEMPTS):
            time.sleep(READ_INTERVAL_SEC)
            frame = grab()
            if frame is None or not self.visible(frame):
                continue
            reading = vision.read_result(frame, self.templates, self.threshold)
            if reading.complete and reading == previous:
                return reading, True
            previous = reading
        return reading, False

    def handle(self, reading: vision.Reading, stable: bool) -> None:
        status, message = "error", ""
        try:
            if not stable:
                raise ServiceError("화면을 확실하게 읽지 못함")
            status, message = self.process(reading)
        except ServiceError as e:
            message = f"⚠️ 신기록을 등록하지 못했어요: {e}\n화면에서 읽은 값: {describe(reading)}"
        except Exception as e:
            log.error("처리 중 예기치 못한 오류: %s", type(e).__name__)
            message = f"⚠️ 신기록을 등록하지 못했어요: {type(e).__name__}\n화면에서 읽은 값: {describe(reading)}"
        log.info("%s", message.replace("\n", " / "))
        self.save(reading, status, message)
        if status == "unchanged" and not self.config.get("notify_no_change", False):
            return
        try:
            services.notify(self.config["discord_webhook_url"], ("[테스트] " if self.dry_run else "") + message)
        except ServiceError as e:
            log.error("%s", e)

    def process(self, reading: vision.Reading) -> tuple[str, str]:
        song = self.songs.find(reading.title)
        score = reading.accuracy
        label = f"**{song['name']}** {reading.button}B {reading.pattern}"
        combo = " (MAX COMBO)" if reading.max_combo else ""
        old = self.archive.record(song, reading.button, reading.pattern)
        before = f"{old['score']:.2f}%" if old else "기록 없음"
        if old and score <= old["score"]:
            return "unchanged", f"➖ {label}\n{before} 변화 없음 (이번 {score:.2f}%)"
        if self.dry_run:
            return "dry_run", f"🏆 {label}\n{before} → {score:.2f}%{combo} (등록 안 함)"
        updated = self.archive.register(
            song, reading.button, reading.pattern, score, reading.max_combo, self.config["judge"]
        )
        if not updated:
            return "unchanged", f"➖ {label}\n{before} 변화 없음 (서버에 더 좋은 기록이 있음)"
        return "registered", f"🏆 {label}\n{before} → {score:.2f}%{combo}"

    def save(self, reading: vision.Reading, status: str, message: str) -> None:
        entry = {
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "status": status, **vars(reading), "message": message,
        }
        with open(ROOT / "records.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def describe(reading: vision.Reading) -> str:
    score = "?" if reading.score_raw is None else reading.score_raw
    return (f"제목 '{reading.title or '?'}', {reading.button or '?'}B, "
            f"{reading.pattern or '?'}, SCORE {score}, MAX COMBO {'O' if reading.max_combo else 'X'}")


def wait_for_frame(config_title: str, image: str | None) -> np.ndarray:
    if image:
        frame = cv2.imdecode(np.fromfile(image, np.uint8), cv2.IMREAD_GRAYSCALE)
        if frame is None:
            raise ServiceError(f"이미지를 읽을 수 없음: {image}")
        return frame
    screen = vision.GameScreen(config_title)
    print("게임 창을 클릭해 앞으로 가져오세요. (30초 대기)")
    for _ in range(60):
        if screen.grab() is not None:
            time.sleep(1)  # 창이 완전히 앞으로 나온 뒤 다시 캡처합니다.
            if (frame := screen.grab()) is not None:
                return frame
        time.sleep(0.5)
    raise ServiceError(f"'{config_title}' 창이 앞에 나오지 않았습니다.")


def check(frame: np.ndarray, templates: vision.Templates, threshold: float) -> None:
    for name in vision.BADGES:
        if name in templates.images:
            print(f"{name}: 유사도 {templates.score(frame, name):.3f} (기준 {threshold})")
        else:
            print(f"{name}: 뱃지 이미지 없음")
    if vision.MAX_COMBO in templates.missing:
        return
    reading = vision.read_result(frame, templates, threshold)
    print(describe(reading))
    try:
        print("곡 목록 대조:", SongDB.load(ROOT / "songs.json").find(reading.title)["name"])
    except ServiceError as e:
        print("곡 목록 대조:", e)


def run(config: dict, dry_run: bool) -> None:
    setup_tesseract()
    templates = vision.Templates(ROOT / "templates")
    if templates.missing:
        raise ServiceError("뱃지 이미지가 없습니다. 먼저 --capture로 저장하세요: " + ", ".join(templates.missing))
    screen = vision.GameScreen(config.get("window_title", "DJMAX RESPECT V"))
    songs = SongDB.load(ROOT / "songs.json")
    client = Client(Path(config["client_exe"]))
    log.info("V-Archive 클라이언트 %s", "실행함" if client.launch() else "이미 실행 중")
    if client.account() is None:
        log.info("account.txt를 기다리는 중입니다. 클라이언트에서 로그인하세요.")
        while client.account() is None:
            time.sleep(2)
    archive = Archive(client.account, config.get("nickname", ""), config.get("lookup_token", ""))
    addon = Addon(config, songs, archive, templates, dry_run)
    log.info("감시 시작 (곡 %d개%s). Ctrl+C로 종료합니다.", len(songs.songs), ", 테스트 모드" if dry_run else "")
    while True:
        try:
            addon.step(screen.grab)
        except Exception as e:
            log.error("화면 확인 중 오류: %s", type(e).__name__)
        time.sleep(POLL_SEC)


def main() -> int:
    parser = argparse.ArgumentParser(description="DJMAX 신기록 자동 등록")
    parser.add_argument("--dry-run", action="store_true", help="V-Archive에 등록하지 않음")
    parser.add_argument("--capture", choices=list(vision.BADGES), help="뱃지 이미지 저장")
    parser.add_argument("--check", action="store_true", help="현재 화면 인식 결과 출력")
    parser.add_argument("--image", help="화면 대신 사용할 스크린샷 (--capture, --check)")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.handlers.RotatingFileHandler(ROOT / "addon.log", maxBytes=1_000_000,
                                                 backupCount=2, encoding="utf-8"),
        ],
    )
    try:
        if args.capture or args.check:
            path = ROOT / "config.toml"
            config = tomllib.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
            frame = wait_for_frame(config.get("window_title", "DJMAX RESPECT V"), args.image)
            templates = vision.Templates(ROOT / "templates")
            if args.capture:
                print("저장함:", templates.save(frame, args.capture))
            else:
                setup_tesseract()
                check(frame, templates, config.get("badge_threshold", 0.8))
        else:
            run(load_config(), args.dry_run)
    except ServiceError as e:
        log.error("%s", e)
        return 1
    except KeyboardInterrupt:
        log.info("종료합니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
