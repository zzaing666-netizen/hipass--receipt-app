하이패스 영수증 정리 웹앱 (갤럭시 / 아이폰 공용)

포함 기능
- 여러 PDF 업로드
- 텍스트가 포함된 하이패스 홈페이지 PDF에서 영수증 테두리/날짜/금액 추출
- 날짜 및 시간 오름차순 정렬
- 영수증 원본을 개별 이미지로 잘라 148 x 224mm 페이지에 최대 6개 배치
- 날짜는 12/4 형식, Lato Light 글꼴
- 마지막 줄은 왼쪽 정렬, 빈 칸은 출력하지 않음
- PDF 다운로드
- PWA manifest 및 서비스 워커 포함 (홈 화면 추가 가능)

로컬 실행
1. Python 3.11 이상 설치
2. 터미널에서 이 폴더로 이동
3. python -m venv .venv
4. Windows: .venv\\Scripts\\activate
   macOS/Linux: source .venv/bin/activate
5. pip install -r requirements.txt
6. uvicorn main:app --host 0.0.0.0 --port 8000
7. 브라우저에서 http://localhost:8000 접속

인터넷 공개 배포
- Docker 지원 호스팅(Render, Railway, Fly.io 등)에 이 폴더를 배포합니다.
- 시작 명령은 Dockerfile에 포함되어 있습니다.
- 배포 후 발급된 HTTPS 주소를 갤럭시/아이폰에서 열면 됩니다.
- 갤럭시 Chrome: 메뉴 > 앱 설치 또는 홈 화면에 추가
- iPhone Safari: 공유 > 홈 화면에 추가

중요 제한
- 이 환경에서는 외부 호스팅 계정에 로그인하거나 도메인을 배포할 권한이 없어 공개 인터넷 주소를 직접 발급할 수 없습니다.
- 현재 버전은 PDF 내부에 텍스트와 벡터 영수증 테두리가 있는 하이패스 홈페이지 PDF를 대상으로 합니다. 스캔 이미지 PDF/OCR 영수증은 아직 지원하지 않습니다.
- 업로드 파일은 메모리 내 작업 목록에 임시 보관됩니다. 실제 공개 운영 전에는 인증, 자동 만료, 저장공간/개인정보 정책을 추가하는 것을 권장합니다.
- 결과는 PDF입니다. HWP 생성은 모바일 브라우저에서 직접 지원하지 않고, PC 한글에서 PDF를 열어 변환하는 방식이 필요합니다.
