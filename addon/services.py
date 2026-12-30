"""V-Archive API, 곡 목록 대조, V-Archive 클라이언트, Discord.

API 스펙: https://github.com/djmax-in/openapi/wiki
주의: 토큰과 Discord 웹훅 주소가 로그에 남지 않도록 예외 메시지를 그대로 기록하지 않습니다.
"""

import difflib
import json
import os
import re
import subprocess
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote

import requests

BASE_URL = "https://v-archive.net"
TIMEOUT = 10
PATTERN_NAMES = {"NM": "NORMAL", "HD": "HARD", "MX": "MAXIMUM", "SC": "SC"}


class ServiceError(Exception):
    """사용자에게 그대로 보여줘도 되는(비밀값이 없는) 오류."""


def request(method: str, url: str, what: str, attempts: int = 3, **kwargs) -> requests.Response:
    """일시적인 오류(연결 실패, 429, 5xx)만 재시도합니다."""
    problem = ""
    for attempt in range(attempts):
        if attempt:
            time.sleep(2 * attempt)
        try:
            response = requests.request(method, url, timeout=TIMEOUT, **kwargs)
        except requests.RequestException as e:
            problem = type(e).__name__
            continue
        if response.status_code != 429 and response.status_code < 500:
            return response
        problem = f"HTTP {response.status_code}"
    raise ServiceError(f"{what} 실패 ({problem})")


def _json(response: requests.Response, what: str):
    try:
        return response.json()
    except ValueError:
        raise ServiceError(f"{what} 실패 (HTTP {response.status_code}, JSON 응답 아님)") from None


# ---------------------------------------------------------------- 곡 목록

def normalize(title: str) -> str:
    text = unicodedata.normalize("NFKC", title).casefold()
    return "".join(ch for ch in text if ch.isalnum())


class SongMatchError(ServiceError):
    pass


class SongDB:
    def __init__(self, songs: list[dict]):
        self.songs = songs
        self.by_key: dict[str, list[dict]] = {}
        for song in songs:
            key = normalize(song["name"])
            if key:
                self.by_key.setdefault(key, []).append(song)

    @classmethod
    def load(cls, cache: Path) -> "SongDB":
        """최신 목록을 받고, 실패하면 지난번에 저장한 목록을 사용합니다."""
        try:
            response = request("GET", f"{BASE_URL}/db/v2/songs.json", "곡 목록 조회")
            songs = _json(response, "곡 목록 조회")
            if isinstance(songs, dict):
                songs = songs.get("songs")
            if response.status_code != 200 or not songs or not {"title", "name"} <= songs[0].keys():
                raise ServiceError("곡 목록 형식이 예상과 다릅니다")
            cache.write_text(json.dumps(songs, ensure_ascii=False), encoding="utf-8")
        except ServiceError:
            if not cache.exists():
                raise
            songs = json.loads(cache.read_text(encoding="utf-8"))
        return cls(songs)

    def find(self, text: str) -> dict:
        """OCR 제목에 해당하는 곡. 확실하지 않으면 SongMatchError."""
        key = normalize(text)
        if key not in self.by_key:
            digits = re.findall(r"\d", key)
            ranked = sorted(
                ((difflib.SequenceMatcher(None, key, k).ratio(), k) for k in self.by_key), reverse=True
            )[:2]
            if not ranked or ranked[0][0] < 0.85:
                raise SongMatchError(f"곡 목록에서 '{text}'을(를) 찾지 못함")
            if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.05:
                raise SongMatchError(f"'{text}'과(와) 비슷한 곡이 여러 개 있음")
            key = ranked[0][1]
            if re.findall(r"\d", key) != digits:
                raise SongMatchError(f"'{text}'의 숫자가 곡 목록과 다름")
        songs = self.by_key[key]
        if len(songs) > 1:
            raise SongMatchError(f"'{songs[0]['name']}'은(는) 제목이 같은 곡이 여러 개라 구분할 수 없음")
        return songs[0]


# ---------------------------------------------------------------- V-Archive

def parse_account(text: str) -> tuple[int, str] | None:
    match = re.fullmatch(r"\s*(\d+)\s+(\S+)\s*", text.lstrip("\ufeff"))
    return (int(match.group(1)), match.group(2)) if match else None


class Client:
    """V-Archive Windows 클라이언트 실행과 account.txt 읽기."""

    def __init__(self, exe: Path):
        self.exe = exe
        self.account_file = exe.parent / "account.txt"

    def launch(self) -> bool:
        """실행 중이 아니면 켭니다. 새로 켰으면 True."""
        if not self.exe.is_file():
            raise ServiceError(f"V-Archive 클라이언트를 찾을 수 없음: {self.exe}")
        listing = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {self.exe.name}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, errors="replace",
        ).stdout
        if f'"{self.exe.name.lower()}"' in listing.lower():
            return False
        os.startfile(self.exe, cwd=str(self.exe.parent))
        return True

    def account(self) -> tuple[int, str] | None:
        try:
            return parse_account(self.account_file.read_text(encoding="utf-8"))
        except OSError:
            return None


class Archive:
    def __init__(self, account, nickname: str = "", lookup_token: str = ""):
        self.account = account  # () -> (userNo, token) | None
        self.nickname = nickname
        self.lookup_token = lookup_token

    def record(self, song: dict, button: int, pattern: str) -> dict | None:
        """해당 패턴의 기존 기록. 기록이 없으면 None."""
        what = "기존 기록 조회"
        if self.lookup_token:
            url = f"{BASE_URL}/api/v2/open-token/archive/button/{button}"
            headers = {"Authorization": self.lookup_token}
        else:
            url = f"{BASE_URL}/api/v2/archive/{quote(self.nickname, safe='')}/button/{button}"
            headers = {}
        response = request("GET", url, what, params={"title": song["title"]}, headers=headers)
        data = _json(response, what)
        if response.status_code != 200 or not data.get("success"):
            raise ServiceError(f"{what} 실패 (HTTP {response.status_code}: {data.get('message', '')})")
        for record in data["records"]:
            if record["title"] == song["title"] and record["pattern"] == pattern:
                return record
        return None

    def register(self, song: dict, button: int, pattern: str, score: float,
                 max_combo: bool, judge: str) -> bool:
        """등록하고, 서버가 기록을 갱신했으면 True."""
        what = "기록 등록"
        account = self.account()
        if account is None:
            raise ServiceError(f"{what} 실패 (account.txt를 읽을 수 없음)")
        user_no, token = account
        # 더 낮은 점수는 서버가 무시하므로 재시도로 중복 전송돼도 안전합니다.
        response = request(
            "POST", f"{BASE_URL}/client/open/{user_no}/score", what,
            headers={"Authorization": token},
            json={
                "name": song["name"], "button": button, "pattern": PATTERN_NAMES[pattern],
                "judge": judge, "score": score, "maxCombo": int(max_combo),
            },
        )
        data = _json(response, what)
        if response.status_code != 200 or not data.get("success"):
            raise ServiceError(f"{what} 실패 (HTTP {response.status_code}: {data.get('message', '')})")
        return bool(data.get("update"))


# ---------------------------------------------------------------- Discord

def notify(webhook_url: str, text: str) -> None:
    response = request(
        "POST", webhook_url, "Discord 알림",
        json={"content": text[:2000], "allowed_mentions": {"parse": []}},
    )
    if response.status_code >= 300:
        raise ServiceError(f"Discord 알림 실패 (HTTP {response.status_code})")
