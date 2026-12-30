"""게임 화면 캡처, 뱃지 감지, OCR.

좌표는 모두 게임 화면(창 테두리·제목 표시줄 제외) 대비 비율이며
850x478 캡처에서 측정한 값입니다.
"""

import ctypes
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pytesseract

# (중심 x, 중심 y, 너비, 높이)
NEW_RECORD = "new_record"
MAX_COMBO = "max_combo"
BADGES = {
    NEW_RECORD: (0.4988, 0.8096, 0.2094, 0.0418),
    MAX_COMBO: (0.5576, 0.4770, 0.0612, 0.0837),
}
TEXT_REGIONS = {
    "title": (0.5235, 0.0272, 0.2706, 0.0293),
    "button": (0.0706, 0.0460, 0.1176, 0.0418),
    "pattern": (0.3824, 0.0879, 0.0588, 0.0251),
    "score": (0.5029, 0.6967, 0.2176, 0.0628),
}
MARGIN = 0.01
LEGACY_TEMPLATE_WIDTH = 850

PATTERN_WORDS = {
    "NM": "NM", "NORMAL": "NM",
    "HD": "HD", "HARD": "HD",
    "MX": "MX", "MAXIMUM": "MX",
    "SC": "SC",
}


@dataclass(frozen=True)
class Reading:
    title: str
    button: int | None
    pattern: str | None
    score_raw: int | None  # 화면의 SCORE 숫자 (0 ~ 1,000,000)
    max_combo: bool

    @property
    def complete(self) -> bool:
        return bool(self.title) and None not in (self.button, self.pattern, self.score_raw)

    @property
    def accuracy(self) -> float:
        # 실제보다 높은 값이 등록되지 않도록 소수 셋째 자리부터는 버립니다.
        return (self.score_raw // 100) / 100


def crop(frame: np.ndarray, region: tuple, margin: float = MARGIN) -> np.ndarray:
    h, w = frame.shape[:2]
    cx, cy, rw, rh = region
    x1, x2 = (cx - rw / 2 - margin) * w, (cx + rw / 2 + margin) * w
    y1, y2 = (cy - rh / 2 - margin) * h, (cy + rh / 2 + margin) * h
    return frame[max(0, round(y1)):round(y2), max(0, round(x1)):round(x2)]


class GameScreen:
    """Windows에서 게임 창의 화면 부분만 캡처합니다."""

    def __init__(self, title: str):
        if sys.platform != "win32":
            raise RuntimeError("화면 캡처는 Windows에서만 동작합니다.")
        import mss

        # 배율(125% 등)이 적용된 모니터에서도 실제 픽셀 좌표를 얻습니다.
        ctypes.windll.user32.SetProcessDPIAware()
        self.title = title
        self.sct = mss.mss()

    def grab(self) -> np.ndarray | None:
        """그레이스케일 화면. 창이 없거나 최소화됐거나 뒤에 가려졌으면 None."""
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.FindWindowW(None, self.title)
        if not hwnd or user32.GetForegroundWindow() != hwnd:
            return None
        rect, origin = wintypes.RECT(), wintypes.POINT(0, 0)
        user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect))
        user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(origin))
        if rect.right < 100 or rect.bottom < 100:
            return None
        shot = self.sct.grab(
            {"left": origin.x, "top": origin.y, "width": rect.right, "height": rect.bottom}
        )
        return cv2.cvtColor(np.array(shot), cv2.COLOR_BGRA2GRAY)


class Templates:
    """뱃지 이미지. 파일명에 캡처 당시 화면 너비를 기록합니다 (new_record@1920.png)."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.images: dict[str, tuple[np.ndarray, int]] = {}
        for name in BADGES:
            for path in sorted(folder.glob(f"{name}@*.png")):
                self._load(name, path, int(path.stem.split("@")[1]))
            legacy = folder / f"{name}_template.png"
            if name not in self.images and legacy.exists():
                self._load(name, legacy, LEGACY_TEMPLATE_WIDTH)

    def _load(self, name: str, path: Path, width: int) -> None:
        # cv2.imread는 한글 경로를 읽지 못하므로 직접 읽어 디코딩합니다.
        image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise RuntimeError(f"뱃지 이미지를 읽을 수 없습니다: {path}")
        self.images[name] = (image, width)

    @property
    def missing(self) -> list[str]:
        return [name for name in BADGES if name not in self.images]

    def score(self, frame: np.ndarray, name: str) -> float:
        image, width = self.images[name]
        scale = frame.shape[1] / width
        if scale != 1:
            size = (max(1, round(image.shape[1] * scale)), max(1, round(image.shape[0] * scale)))
            image = cv2.resize(image, size, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
        area = crop(frame, BADGES[name])
        if area.shape[0] < image.shape[0] or area.shape[1] < image.shape[1]:
            return 0.0
        # 단색 화면(로딩 등)에서는 상관계수가 정의되지 않습니다.
        if area.std() < 1:
            return 0.0
        value = float(cv2.matchTemplate(area, image, cv2.TM_CCOEFF_NORMED).max())
        return value if np.isfinite(value) else 0.0

    def save(self, frame: np.ndarray, name: str) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{name}@{frame.shape[1]}.png"
        for old in self.folder.glob(f"{name}@*.png"):
            old.unlink()
        cv2.imencode(".png", crop(frame, BADGES[name], margin=0))[1].tofile(path)
        return path


def _ocr(image: np.ndarray, lang: str, height: int = 96, whitelist: str = "") -> str:
    scale = height / image.shape[0]
    image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    _, binary = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if binary.mean() < 127:  # Tesseract는 밝은 배경의 어두운 글자를 더 잘 읽습니다.
        binary = 255 - binary
    binary = cv2.copyMakeBorder(binary, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    config = "--psm 7"
    if whitelist:
        config += f" -c tessedit_char_whitelist={whitelist}"
    return pytesseract.image_to_string(binary, lang=lang, config=config).strip()


def parse_button(text: str) -> int | None:
    match = re.search(r"([4568])\s*[Bb8]", text)
    if match:
        return int(match.group(1))
    digits = set(re.findall(r"[4568]", text))
    return int(digits.pop()) if len(digits) == 1 else None


def parse_pattern(text: str) -> str | None:
    found = {PATTERN_WORDS[w] for w in re.findall(r"[A-Z]+", text.upper()) if w in PATTERN_WORDS}
    return found.pop() if len(found) == 1 else None


def parse_score(text: str) -> int | None:
    digits = re.sub(r"\D", "", text)
    # 자릿수가 빠지거나 더해진 오인식을 막기 위해 6자리 숫자 또는 만점만 인정합니다.
    if digits == "1000000" or (len(digits) == 6 and digits[0] != "0"):
        return int(digits)
    return None


def read_score(area: np.ndarray) -> int | None:
    """크기를 달리해 두 번 읽고, 결과가 같을 때만 인정합니다."""
    values = {parse_score(_ocr(area, "eng", height, "0123456789")) for height in (72, 110)}
    return values.pop() if len(values) == 1 else None


def read_result(frame: np.ndarray, templates: Templates, threshold: float) -> Reading:
    areas = {name: crop(frame, region) for name, region in TEXT_REGIONS.items()}
    score = read_score(areas["score"])
    return Reading(
        title=" ".join(_ocr(areas["title"], "eng+kor").split()),
        button=parse_button(_ocr(areas["button"], "eng")),
        pattern=parse_pattern(_ocr(areas["pattern"], "eng")),
        score_raw=score,
        max_combo=score == 1_000_000 or templates.score(frame, MAX_COMBO) >= threshold,
    )
