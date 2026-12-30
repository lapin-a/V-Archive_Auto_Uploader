# DJMAX 신기록 자동 등록 애드온

결과 화면의 NEW RECORD를 감지해 V-Archive의 기존 기록과 비교하고, 더 높으면 등록한 뒤 Discord로 알립니다.
Windows PC에서 단독으로 동작하며 Make/n8n이 필요 없습니다. 시작할 때 V-Archive 클라이언트도 함께 켭니다.

## 준비

1. [Python 3.11 이상](https://www.python.org/downloads/) 설치 ("Add python.exe to PATH" 체크)
2. [Tesseract-OCR](https://github.com/UB-Mannheim/tesseract/wiki) 설치 (추가 언어에서 **Korean** 체크)
3. 이 폴더에서 `pip install -r requirements.txt`
4. `config.example.toml`을 `config.toml`로 복사해 값 채우기
   - 토큰과 Discord 웹훅 주소는 비밀번호와 같습니다. `config.toml`과 `account.txt`는 공유하지 마세요.
5. 뱃지 이미지 저장: 결과 화면에 뱃지가 떠 있을 때 실행하고 게임 창을 클릭합니다.
   - `python main.py --capture new_record`
   - `python main.py --capture max_combo`
   - 스크린샷으로도 가능: `python main.py --capture new_record --image 스크린샷.png`
     (창 테두리 없이 게임 화면만 담긴 16:9 이미지)
   - `templates` 폴더의 이미지를 열어 뱃지가 잘리지 않았는지 확인하세요.

## 확인 후 사용

1. `python main.py --check` : 지금 화면에서 읽은 제목·버튼·패턴·점수를 출력합니다. 전송은 하지 않습니다.
2. `python main.py --dry-run` : V-Archive에 등록하지 않고 Discord에 `[테스트]` 알림만 보냅니다.
3. 값이 맞으면 `start.bat`을 더블클릭해 사용합니다.

## 동작 방식

- 점수 연출이 끝나 같은 값이 연속 두 번 읽힐 때만 등록합니다. 값이나 곡 제목이 불확실하면 등록하지 않고 Discord로 알립니다.
- 정확도는 SCORE ÷ 10000이며 소수 셋째 자리부터 버립니다 (986267 → 98.62).
- 기존 기록이 없거나 새 점수가 더 높을 때만 등록합니다. 변화 없음 알림은 `notify_no_change`로 켭니다.
- 처리 결과는 `records.jsonl`, 실행 로그는 `addon.log`에 남습니다.

## 한계

- 게임 창이 맨 앞에 있을 때만 감지합니다. 전체 화면에서 캡처가 검게 나오면 창 모드나 테두리 없는 창 모드를 쓰세요.
- 제목이 같은 곡(Alone, Urban Night, Voyage, Showdown 등)은 구분하지 못해 등록하지 않고 알림만 보냅니다.
- 판정 모드는 화면에서 구분하지 않고 `config.toml`의 `judge` 값을 그대로 사용합니다. 모드를 바꾸면 함께 바꾸세요.
- 인터넷 오류로 등록에 실패한 기록은 자동으로 다시 등록하지 않습니다. Discord 알림이나 `records.jsonl`을 보고 직접 등록하세요.
