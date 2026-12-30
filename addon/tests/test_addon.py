"""합성 화면과 로컬 가짜 서버로 하는 테스트. 실제 게임 화면이나 V-Archive에는 접속하지 않습니다.

실행: pip install pytest pillow && pytest addon/tests
"""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main
import services
import vision

SONGS = [
    {"title": 1, "name": "비상 ~Stay With Me~"},
    {"title": 2, "name": "Alone"}, {"title": 3, "name": "Alone"},
    {"title": 4, "name": "Nightmare"}, {"title": 5, "name": "Season 2"},
    {"title": 6, "name": "We're All Gonna Die"},
]


@pytest.fixture
def server(monkeypatch, tmp_path):
    state = {"calls": [], "records": [], "update": True, "register_status": 200}

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, data):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            state["calls"].append(("GET", self.path, self.headers.get("Authorization"), None))
            self.reply(200, {"success": True, "records": state["records"]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["calls"].append(("POST", self.path, self.headers.get("Authorization"), body))
            if self.path == "/discord":
                self.reply(200, {})
            elif state["register_status"] == 200:
                self.reply(200, {"success": True, "update": state["update"]})
            else:
                self.reply(state["register_status"], {"errorCode": 211, "message": "Not Registered Pattern."})

        def log_message(self, *args):
            pass

    http = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{http.server_port}"
    monkeypatch.setattr(services, "BASE_URL", base)
    monkeypatch.setattr(services.time, "sleep", lambda s: None)
    monkeypatch.setattr(main, "ROOT", tmp_path)
    state["base"] = base
    state["posts"] = lambda path: [c for c in state["calls"] if c[0] == "POST" and path in c[1]]
    yield state
    http.shutdown()


def make_addon(server, dry_run=False, templates=None, **config):
    config = {"discord_webhook_url": server["base"] + "/discord", "judge": "NM", **config}
    archive = services.Archive(lambda: (7, "secret-token"), nickname="닉/네임")
    return main.Addon(config, services.SongDB(SONGS), archive, templates, dry_run)


READING = vision.Reading("We're All Gonna Die", 6, "MX", 986267, True)


def test_registers_higher_score_and_notifies(server):
    server["records"] = [{"title": 6, "pattern": "SC", "score": 99.9}, {"title": 6, "pattern": "MX", "score": 97.1}]
    make_addon(server).handle(READING, True)
    _, path, auth, body = server["posts"]("/client/open")[0]
    assert (path, auth) == ("/client/open/7/score", "secret-token")
    assert body == {"name": "We're All Gonna Die", "button": 6, "pattern": "MAXIMUM",
                    "judge": "NM", "score": 98.62, "maxCombo": 1}
    assert "97.10% → 98.62%" in server["posts"]("/discord")[0][3]["content"]
    assert server["calls"][0][1] == "/api/v2/archive/%EB%8B%89%2F%EB%84%A4%EC%9E%84/button/6?title=6"


def test_first_record_registers(server):
    make_addon(server).handle(READING, True)
    assert "기록 없음 → 98.62%" in server["posts"]("/discord")[0][3]["content"]
    assert len(server["posts"]("/client/open")) == 1


@pytest.mark.parametrize("notify", [False, True])
def test_not_higher_is_not_registered(server, notify):
    server["records"] = [{"title": 6, "pattern": "MX", "score": 98.62}]
    make_addon(server, notify_no_change=notify).handle(READING, True)
    assert not server["posts"]("/client/open")
    assert len(server["posts"]("/discord")) == int(notify)


def test_dry_run_and_unstable_do_not_register(server):
    make_addon(server, dry_run=True).handle(READING, True)
    make_addon(server).handle(READING, False)
    assert not server["posts"]("/client/open")
    assert len(server["posts"]("/discord")) == 2


def test_register_error_is_reported_without_token(server):
    server["register_status"] = 404
    make_addon(server).handle(READING, True)
    text = server["posts"]("/discord")[0][3]["content"]
    assert "Not Registered Pattern" in text and "secret-token" not in text


def test_connection_error_hides_url():
    with pytest.raises(services.ServiceError) as e:
        services.request("POST", "http://127.0.0.1:1/SECRET", "Discord 알림", attempts=1)
    assert "SECRET" not in str(e.value)


@pytest.mark.parametrize("text,expected", [
    ("비상 Stay With Me", 1), ("Were All Gonna Dle", 6), ("NIGHTMARE", 4),
    ("Alone", None), ("Season 3", None), ("완전히 다른 곡", None), ("", None),
])
def test_song_match(text, expected):
    db = services.SongDB(SONGS)
    if expected is None:
        with pytest.raises(services.SongMatchError):
            db.find(text)
    else:
        assert db.find(text)["title"] == expected


def test_parsers():
    assert services.parse_account("\ufeff1 95d6-aa\r\n") == (1, "95d6-aa")
    assert services.parse_account("1") is None
    assert [vision.parse_button(t) for t in ("4B TUNES", "68", "8", "4 6", "")] == [4, 6, 8, None, None]
    assert [vision.parse_pattern(t) for t in ("MX", "|SC.", "NM HD", "X")] == ["MX", "SC", None, None]
    assert [vision.parse_score(t) for t in ("986,267", "1000000", "98626", "9862671")] == [986267, 1000000, None, None]


# ---------------------------------------------------------------- 합성 화면

def draw(width, height, new_record=True, max_combo=True, score="986267"):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("L", (width, height), 30)
    pen = ImageDraw.Draw(image)

    def text(region, value):
        size = int(region[3] * height * 0.85)
        font = ImageFont.truetype("/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf", size)
        pen.text((region[0] * width, region[1] * height), value, 235, font=font, anchor="mm")

    text(vision.TEXT_REGIONS["title"], "비상 ~Stay With Me~")
    text(vision.TEXT_REGIONS["button"], "6B")
    text(vision.TEXT_REGIONS["pattern"], "SC")
    text(vision.TEXT_REGIONS["score"], score)
    if new_record:
        text(vision.BADGES["new_record"], "NEW RECORD")
    if max_combo:
        x, y, w, h = vision.BADGES["max_combo"]
        pen.ellipse([(x - w / 2.2) * width, (y - h / 2.2) * height,
                     (x + w / 2.2) * width, (y + h / 2.2) * height], outline=240, width=max(2, width // 300))
        pen.line([(x - w / 4) * width, y * height, (x + w / 4) * width, y * height], fill=240, width=width // 200)
    return np.array(image)


@pytest.fixture
def templates(tmp_path):
    pytest.importorskip("PIL")
    if not Path("/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf").exists():
        pytest.skip("NanumGothic 글꼴 필요")
    store = vision.Templates(tmp_path / "한글 폴더")
    for name in vision.BADGES:
        store.save(draw(1920, 1080), name)
    return vision.Templates(tmp_path / "한글 폴더")


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (2560, 1440)])
def test_reads_synthetic_screen(templates, size):
    frame = draw(*size)
    assert templates.score(frame, "new_record") > 0.8
    assert templates.score(draw(*size, new_record=False), "new_record") < 0.8
    reading = vision.read_result(frame, templates, 0.8)
    assert (reading.button, reading.pattern, reading.score_raw, reading.max_combo) == (6, "SC", 986267, True)
    assert services.SongDB(SONGS).find(reading.title)["title"] == 1
    assert not vision.read_result(draw(*size, max_combo=False), templates, 0.8).max_combo


def test_full_flow_waits_for_score_and_sends_once(server, templates, monkeypatch):
    monkeypatch.setattr(main.time, "sleep", lambda s: None)
    blank = draw(1280, 720, new_record=False)
    counting = [draw(1280, 720, score=s) for s in ("412345", "812345")]
    final = draw(1280, 720)
    frames = iter([blank, *([counting[0]] * 2), counting[1]] + [final] * 8 + [None] * 3)
    addon = make_addon(server, templates=templates)
    for _ in range(9):
        addon.step(lambda: next(frames, final))
    posts = server["posts"]("/client/open")
    assert len(posts) == 1 and posts[0][3]["score"] == 98.62
