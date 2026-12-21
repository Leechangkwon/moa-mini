(function () {
  "use strict";

  var VIEW_ORDER = [
    "overview",
    "background",
    "principle",
    "prereq",
    "simulator",
    "howto",
    "governance"
  ];

  var VIEW_META = {
    overview: {
      label: "통합 16:9 보드",
      kicker: "OVERVIEW · KAKAOTALK FREE AI AGENT & MULTI-ACCOUNT",
      headline: "기본 설치는 기기당 1계정이지만 OS 공간 격리와 방 분기로 단일 기기 다중 연동이 가능합니다",
      subline: "공식 봇 API가 없는 일반 단톡방에 공기계·GAS·Gemini로 무료 AI 비서를 붙이고 다계정·다중 방으로 확장하는 전체 논리입니다."
    },
    background: {
      label: "01 배경·목적",
      kicker: "01 · BACKGROUND & PURPOSE",
      headline: "공식 봇 API가 없는 일반 단톡방에 서버비 0원으로 실행형 AI 비서를 도입하기 위한 구조입니다",
      subline: "단순 대화 응답을 넘어 실시간 웹 검색과 구글 캘린더·시트 등록을 수행하며 1기기 다중 확장까지 목표로 합니다."
    },
    principle: {
      label: "02 동작 원리",
      kicker: "02 · HOW IT WORKS & WHY 1-ACCOUNT DEFAULT",
      headline: "카톡 앱 변조 없이 안드로이드 상단 알림창의 읽기 권한과 답장 기능을 중계해 AI와 통신합니다",
      subline: "상단바 알림 기반이라 기본은 1기기 1계정이지만 OS 공간 분리 또는 room 이름 분기로 다중 연동이 가능해집니다."
    },
    prereq: {
      label: "03 필수 준비물",
      kicker: "03 · PREREQUISITES & RESOURCE CALCULATOR",
      headline: "안드로이드 공기계·카톡 부계정·메신저봇R·구글 계정 4가지만 갖추면 월 서버비 0원으로 시작합니다",
      subline: "아래 목표 버튼을 선택하면 필요한 공기계 대수와 고유 전화번호(유심·eSIM) 수량 및 권장 RAM이 즉시 계산됩니다."
    },
    simulator: {
      label: "04 다중 연동 구조",
      kicker: "04 · MULTI-ACCOUNT ARCHITECTURE SIMULATOR",
      headline: "보유한 전화번호 수와 격리 수준에 따라 4가지 다중 연동 아키텍처 중 하나를 선택해 배선합니다",
      subline: "좌측 멀티 레인 패킷 흐름과 우측 구현 구조·4대 카드 비교·분기 코드·체크리스트를 한 화면에서 전환해 확인합니다."
    },
    howto: {
      label: "05 5단계 구축법",
      kicker: "05 · STEP-BY-STEP BUILD ROADMAP",
      headline: "Gemini 키 발급부터 GAS 웹앱 배포·공기계 권한·다중 분기까지 5단계 순서대로 구축합니다",
      subline: "왼쪽 단계를 선택하면 정확한 클릭 경로와 초보자가 가장 자주 틀리는 액세스 권한·재배포 주의점을 바로 볼 수 있습니다."
    },
    governance: {
      label: "06 한계·R5 기준",
      kicker: "06 · CONSTRAINTS & MOA-MINI R5",
      headline: "다중 연동 시 번호 인증·메모리 강제 종료(LMK)·비공식 정지 위험 3대 병목을 반드시 선제 방어해야 합니다",
      subline: "개인·스터디용 무료 봇과 달리 MOA-Mini 실무 환경에서는 헌법 R5에 따라 공식 비즈니스 API 또는 .txt 내보내기만 허용합니다."
    }
  };

  var STEP_LABELS = [
    "1. 메시지 유입",
    "2. 알림·핸들 식별",
    "3. GAS 웹훅 라우팅",
    "4. Gemini 도구 실행",
    "5. 세션 격리 답장"
  ];

  var MINI_LABELS = ["1. 단톡방", "2. 알림포착", "3. GAS서버", "4. Gemini", "5. 자동답장"];

  var PRINCIPLE_DEMOS = {
    calendar: {
      id: "calendar",
      userLabel: "단톡방 입력 (사용자)",
      userText: "!내일 오후 4시에 스터디 정기 회의 일정 추가해줘",
      aiLabel: "AI 실제 실행 및 답장 (Gemini + Calendar)",
      aiText: "[일정 등록 완료] '스터디 정기 회의' 일정이 내일 16:00 구글 캘린더에 실제 등록되었습니다.",
      nodes: [
        { step: "1단계", title: "단톡방 메시지 수신", desc: "공기계 카톡방에 명령어 도착" },
        { step: "2단계", title: "상단 알림 포착", desc: "메신저봇R이 텍스트 추출" },
        { step: "3단계", title: "GAS 웹훅 전송", desc: "무료 HTTPS 서버로 POST" },
        { step: "4단계", title: "Gemini 함수 호출", desc: "날짜·시간 파싱 후 캘린더 등록" },
        { step: "5단계", title: "알림창 자동 답장", desc: "RemoteInput으로 단톡방 회신" }
      ]
    },
    search: {
      id: "search",
      userLabel: "단톡방 입력 (사용자)",
      userText: "!오늘 서울 날씨 어때? 우산 챙겨야 해?",
      aiLabel: "AI 실시간 검색 및 요약 (Gemini + Search)",
      aiText: "오늘 서울은 오후 강수 확률이 70%입니다. 외출 시 접이식 우산을 챙기시는 것을 권장합니다.",
      nodes: [
        { step: "1단계", title: "단톡방 질문 수신", desc: "'!' 접두어 명령어 감지" },
        { step: "2단계", title: "알림 내용 파싱", desc: "발신자와 방 이름(room) 추출" },
        { step: "3단계", title: "GAS 중계 요청", desc: "Gemini API 키 안전 호출" },
        { step: "4단계", title: "최신 웹 검색 실행", desc: "googleSearch 도구로 팩트 조회" },
        { step: "5단계", title: "요약 답변 반환", desc: "해당 단톡방으로 즉시 답장" }
      ]
    },
    sheet: {
      id: "sheet",
      userLabel: "단톡방 입력 (사용자)",
      userText: "!회비 입금 김철수 30000원 장부에 기록해줘",
      aiLabel: "AI 시트 누적 기록 (Gemini + Sheets)",
      aiText: "[장부 기록 완료] 회비관리 시트에 '김철수 · 30,000원' 행을 추가했습니다.",
      nodes: [
        { step: "1단계", title: "단톡방 기록 요청", desc: "자연어 입금 내역 수신" },
        { step: "2단계", title: "메신저봇R 전달", desc: "room='회비관리방' 태그 첨부" },
        { step: "3단계", title: "GAS 방별 라우팅", desc: "회비 시트 ID 매핑 선택" },
        { step: "4단계", title: "시트 행 추가 실행", desc: "금액·이름 구조화 후 appendRow" },
        { step: "5단계", title: "처리 결과 회신", desc: "단톡방에 등록 완료 안내" }
      ]
    }
  };

  var PREREQ_GOALS = {
    basic: {
      items: [
        { label: "필요 공기계 대수", value: "1대", sub: "Android 7.0 이상 구형폰 가능" },
        { label: "필요 전화번호(유심)", value: "1개", sub: "봇 전용 부계정 1회선" },
        { label: "공기계 권장 RAM", value: "3~4GB", sub: "카톡 1 + 메신저봇R 1 세트" },
        { label: "월 서버 고정 비용", value: "₩0", sub: "GAS + Gemini 무료 등급" }
      ]
    },
    multiroom: {
      items: [
        { label: "필요 공기계 대수", value: "1대", sub: "추가 기기·유심 불필요" },
        { label: "필요 전화번호(유심)", value: "1개", sub: "1개 계정을 N개 방에 초대" },
        { label: "공기계 권장 RAM", value: "4GB+", sub: "방별 라우팅은 GAS에서 처리" },
        { label: "월 서버 고정 비용", value: "₩0", sub: "방 이름(room) 매핑으로 확장" }
      ]
    },
    dual: {
      items: [
        { label: "필요 공기계 대수", value: "1대", sub: "삼성 갤럭시 듀얼 메신저 활용" },
        { label: "필요 전화번호(유심)", value: "2개", sub: "본계정 1 + 부계정 1(eSIM 등)" },
        { label: "공기계 권장 RAM", value: "4~6GB", sub: "카톡 2개 + 메신저봇R 1개 상주" },
        { label: "월 서버 고정 비용", value: "₩0", sub: "sbn.getUser() 핸들로 분기" }
      ]
    },
    isolated: {
      items: [
        { label: "필요 공기계 대수", value: "1대", sub: "메인 + 보안폴더 + 워크프로필" },
        { label: "필요 전화번호(유심)", value: "3개", sub: "계정 수만큼 고유 번호 인증" },
        { label: "공기계 권장 RAM", value: "6~8GB+", sub: "3세트 상주 시 LMK 방어 필수" },
        { label: "월 서버 고정 비용", value: "₩0", sub: "공간별 독립 웹훅 URL 연결" }
      ]
    }
  };

  var HOWTO_STEPS = [
    {
      kicker: "STEP 1 · 두뇌 준비",
      title: "Google Gemini 무료 API 키 발급",
      summaryClauses: [
        "AI 비서의 판단과 도구 호출을 담당할 Gemini API 키를 무료로 발급받습니다.",
        "구글 계정만 있으면 서버나 결제 카드 등록 없이 즉시 키를 생성할 수 있습니다."
      ],
      actions: [
        "1. PC 브라우저에서 Google AI Studio(aistudio.google.com)에 구글 계정으로 로그인합니다.",
        "2. 왼쪽 메뉴에서 [Get API key]를 누른 뒤 [Create API key] 버튼을 클릭합니다.",
        "3. Google Cloud 프로젝트를 선택해 'AIzaSy...'로 시작하는 고유 API 키를 생성합니다.",
        "4. 발급된 API 키를 복사해 안전한 곳에 보관하고 외부에 노출되지 않도록 주의합니다."
      ],
      warningTitle: "핵심 주의 · API 키 유출 금지",
      warningText: "API 키는 메신저봇R(스마트폰)이 아니라 구글 앱스 스크립트(GAS) 백엔드 내부에만 저장해야 합니다."
    },
    {
      kicker: "STEP 2 · 무료 서버 구축",
      title: "Google Apps Script(GAS) 작성 및 웹 앱 배포",
      summaryClauses: [
        "집 PC를 24시간 켜두는 대신 구글이 무료로 제공하는 서버리스 환경(GAS)을 만듭니다.",
        "고유 HTTPS 주소를 자동 발급받으므로 포트포워딩이나 ngrok 설정이 전혀 필요 없습니다."
      ],
      actions: [
        "1. Google Apps Script(script.google.com)에서 [새 프로젝트]를 만들고 Gemini 호출·도구 코드를 입력합니다.",
        "2. 우측 상단 [배포] > [새 배포]를 누르고 유형 톱니바퀴에서 [웹 앱]을 선택합니다.",
        "3. '다음 사용자 계정으로 실행: 나', '액세스 권한이 있는 사용자: 모든 사용자(Anyone)'로 지정합니다.",
        "4. 구글 계정 액세스 승인(고급 > 이동 > 허용)을 마친 뒤 생성된 '/exec' 웹 앱 URL을 복사합니다."
      ],
      warningTitle: "초보자 최다 실수 · 액세스 권한 및 재배포 규칙",
      warningText: "액세스 권한을 '모든 사용자'로 열지 않으면 요청이 차단되며, 코드 수정 시 [배포 관리 > 수정 > 새 버전]으로 재배포해야 반영됩니다."
    },
    {
      kicker: "STEP 3 · 공기계 게이트웨이",
      title: "안드로이드 공기계 카톡·메신저봇R 권한 세팅",
      summaryClauses: [
        "공기계에 카카오톡 부계정과 메신저봇R을 설치하고 알림을 읽고 답장할 수 있는 권한을 엽니다.",
        "이 단계의 알림 설정이 하나라도 빠져 있으면 봇이 단톡방 대화를 전혀 감지하지 못합니다."
      ],
      actions: [
        "1. 공기계에 카카오톡(부계정 로그인)과 메신저봇R(GitHub 최신 APK 권장)을 설치합니다.",
        "2. 카카오톡 [설정 > 알림]에서 알림 표시를 켜고, 알림 내용을 반드시 [이름 + 메시지]로 설정합니다.",
        "3. 봇이 활동할 모든 단톡방의 알림이 켜져 있는지 확인합니다(무음방은 감지 불가).",
        "4. 휴대폰 [설정 > 애플리케이션 > 메신저봇R]에서 '알림 접근 허용'을 켜고 배터리를 '제한 없음'으로 변경합니다."
      ],
      warningTitle: "필수 체크 · 알림 내용 및 절전 해제",
      warningText: "카톡 알림 내용이 '메시지만 보기'이거나 단톡방이 무음이면 메신저봇R이 발신자와 방 이름을 파싱할 수 없습니다."
    },
    {
      kicker: "STEP 4 · 다중 연동 분기",
      title: "목표에 맞는 다중 계정·다중 방 분기 코드 적용",
      summaryClauses: [
        "1기기 1계정 기본 제약을 넘어 여러 계정이나 여러 단톡방을 동시에 처리하도록 배선합니다.",
        "보유한 전화번호 수에 따라 공간 격리형(방안 A), 핸들 분기형(방안 B), 방 이름 분기형(방안 C) 중 하나를 적용합니다."
      ],
      actions: [
        "1. [다중 계정 격리형] 보안폴더와 Island 내부에도 카톡·메신저봇R을 각각 깔고 PROFILE_ID를 다르게 지정합니다.",
        "2. [듀얼 메신저형] 갤럭시 듀얼 메신저를 켠 뒤 onNotificationPosted에서 sbn.getUser().hashCode()로 계정을 구분합니다.",
        "3. [추가 번호 없는 다중 방형] 1개 부계정을 여러 단톡방에 초대하고 GAS ROOM_CONFIG에서 data.room별로 분기합니다.",
        "4. 스크립트 저장 후 메신저봇R 목록에서 봇 스위치를 [활성화] 상태로 켭니다."
      ],
      warningTitle: "안정성 팁 · 방 이름 중복 회피",
      warningText: "메신저봇R은 기본적으로 방 이름(room)을 기준으로 답장 세션을 찾으므로 운영 중인 단톡방 이름이 겹치지 않게 관리하십시오."
    },
    {
      kicker: "STEP 5 · 실전 검증",
      title: "단톡방 실전 테스트 및 무응답 트러블슈팅",
      summaryClauses: [
        "본인 스마트폰으로 봇이 들어있는 단톡방에 접속해 검색과 일정 등록이 실제 실행되는지 검증합니다.",
        "응답이 없다면 메신저봇R 로그와 GAS 실행 기록을 순서대로 확인하면 빠르게 원인을 찾을 수 있습니다."
      ],
      actions: [
        "1. 단톡방에 '!오늘 서울 날씨 어때?'를 입력해 Gemini 실시간 웹 검색 답변이 돌아오는지 확인합니다.",
        "2. '!내일 오후 4시 스터디 회의 일정 추가해줘'를 입력한 뒤 실제 구글 캘린더 앱에 일정이 꽂혔는지 확인합니다.",
        "3. 반응이 없다면 공기계 화면에 해당 단톡방이 열려 있지 않은지(열린 방은 상단 알림이 안 뜸) 확인합니다.",
        "4. GAS 에디터 좌측 [실행] 로그에서 웹훅 수신 여부와 Gemini API 응답 오류 코드를 점검합니다."
      ],
      warningTitle: "화면 점유 주의 · 채팅방 밖으로 나와 두기",
      warningText: "공기계 화면에 해당 단톡방이 열려 있으면 안드로이드가 상단 푸시 알림을 띄우지 않아 봇이 반응하지 않습니다."
    }
  ];

  var ARCH_MODES = {
    isolated: {
      id: "isolated",
      badge: "방안 A · OS 공간 완전 격리형",
      category: "multi-account",
      title: "프로필 샌드박스별 1:1 봇 세트 병렬 구동",
      cardHeadline: "OS 공간마다 카톡과 메신저봇R을 1:1 세트로 격리 설치합니다",
      cardSummaryClauses: [
        "메인·보안폴더·Island는 OS 레벨에서 알림 권한이 분리되어",
        "방 이름이 겹쳐도 세션 충돌 없이 다계정 병렬 운영이 가능합니다."
      ],
      specs: [
        { label: "계정 수", val: "2~3개 (최대 4)" },
        { label: "충돌 위험", val: "매우 낮음" },
        { label: "권장 RAM", val: "6~8GB 이상" }
      ],
      structureClauses: [
        "공기계 1대 내부를 메인·보안폴더·워크프로필로 분할한 뒤",
        "각 공간에 카카오톡과 메신저봇R을 독립 세트로 설치합니다.",
        "공간별 메신저봇R이 서로 다른 accountTag를 붙여 GAS로 전송합니다."
      ],
      kvPairs: [
        { k: "핵심 식별자", v: "프로필별 독립 GAS 웹훅 URL / accountTag" },
        { k: "알림 격리", v: "Android UserHandle 단위 완전 격리" },
        { k: "필수 준비물", v: "계정 수만큼의 고유 전화번호 (eSIM·알뜰폰)" },
        { k: "주의 사항", v: "모든 공간 배터리 최적화 '제한 없음' 설정" }
      ],
      lanes: [
        {
          sourceTag: "메인 (User 0)",
          sourceLabel: "카톡 계정 A",
          sourceSub: "스터디방",
          botTag: "메신저봇R A",
          botLabel: "독립 리스너",
          botSub: "account=A",
          targetTag: "GAS 라우터",
          targetLabel: "웹훅 ?bot=A",
          targetSub: "캘린더 A"
        },
        {
          sourceTag: "보안폴더 (150)",
          sourceLabel: "카톡 계정 B",
          sourceSub: "프로젝트방",
          botTag: "메신저봇R B",
          botLabel: "독립 리스너",
          botSub: "account=B",
          targetTag: "GAS 라우터",
          targetLabel: "웹훅 ?bot=B",
          targetSub: "시트 B"
        },
        {
          sourceTag: "Island (워크)",
          sourceLabel: "카톡 계정 C",
          sourceSub: "모니터링방",
          botTag: "메신저봇R C",
          botLabel: "독립 리스너",
          botSub: "account=C",
          targetTag: "GAS 라우터",
          targetLabel: "웹훅 ?bot=C",
          targetSub: "메일 C"
        }
      ],
      telemetry: [
        "3개 OS 공간의 카카오톡이 각 단톡방 푸시 알림을 동시에 수신했습니다.",
        "각 공간에 묶인 메신저봇R A·B·C가 타 공간 간섭 없이 자신의 알림만 포착합니다.",
        "accountTag(A/B/C)와 함께 Google Apps Script 웹 앱으로 HTTPS POST를 전송합니다.",
        "GAS가 계정별 API 키와 캘린더·시트 컨텍스트를 매칭해 Gemini 도구를 호출합니다.",
        "응답 텍스트가 원래 공간의 RemoteInput 답장 세션으로 정확히 반환됩니다."
      ],
      codeTitle: "공간별 메신저봇R + GAS 분기 스크립트",
      code: [
        "const PROFILE_ID = \"bot_secure_folder\";",
        "const GAS_URL = \"https://script.google.com/macros/s/AKfycb.../exec\";",
        "function response(room, msg, sender, isGroupChat, replier) {",
        "  if (!msg.startsWith(\"!\")) return;",
        "  const payload = JSON.stringify({ account: PROFILE_ID, room: room, sender: sender, query: msg.slice(1).trim() });",
        "  const res = org.jsoup.Jsoup.connect(GAS_URL).ignoreContentType(true)",
        "    .requestBody(payload).header(\"Content-Type\", \"application/json\").post().text();",
        "  replier.reply(JSON.parse(res).answer);",
        "}"
      ].join("\n"),
      checklist: [
        "각 공간(메인·보안폴더·Island)에 카카오톡 부계정 별도 번호로 로그인",
        "보안폴더 및 Island 내부에도 메신저봇R APK를 각각 독립 설치",
        "모든 공간의 카카오톡 알림 표시를 [이름 + 메시지]로 고정",
        "단톡방 무음 해제 및 모든 공간의 배터리 제한 없음 적용",
        "GAS doPost()에서 data.account 값 기준 캘린더·시트 ID 분기 테스트"
      ],
      dialogSteps: [
        "1단계: 갤럭시 설정에서 보안 폴더를 활성화하고, 플레이스토어에서 Island(워크 프로필)를 설치합니다.",
        "2단계: 메인 공간, 보안 폴더, Island 내부에 각각 카카오톡과 메신저봇R을 1:1 세트로 설치합니다.",
        "3단계: 각 카카오톡에 서로 다른 전화번호로 생성한 부계정(A, B, C)으로 로그인합니다.",
        "4단계: 각 메신저봇R 스크립트 상단의 PROFILE_ID와 GAS 웹훅 URL을 지정한 뒤 활성화합니다.",
        "5단계: Google Apps Script의 doPost(e)에서 account 파라미터에 따라 Gemini 프롬프트와 도구를 분기합니다."
      ]
    },
    dual: {
      id: "dual",
      badge: "방안 B · 듀얼 메신저 핸들 분기형",
      category: "multi-account",
      title: "단일 메신저봇R에서 sbn.getUser() 핸들로 본캐·부캐 분리",
      cardHeadline: "삼성 듀얼 메신저로 카톡 2개를 띄우고 유저 핸들로 분기합니다",
      cardSummaryClauses: [
        "단일 메신저봇R이 메인과 듀얼 카톡 알림을 모두 읽으므로",
        "sbn.getUser().hashCode() 값으로 계정을 식별해 분기합니다."
      ],
      specs: [
        { label: "계정 수", val: "2개 (본캐+부캐)" },
        { label: "난이도", val: "중간 (핸들)" },
        { label: "권장 기기", val: "삼성 갤럭시" }
      ],
      structureClauses: [
        "메인 카카오톡(User 0)과 듀얼 메신저 카카오톡(User 95 등)을 동시 실행하고",
        "메인 공간의 메신저봇R 하나가 StatusBarNotification(sbn)을 통합 수신합니다.",
        "sbn.getUser().hashCode() 값으로 어느 계정의 알림인지 판별해 라우팅합니다."
      ],
      kvPairs: [
        { k: "핵심 식별자", v: "sbn.getUser().hashCode() (예: 0 vs 95)" },
        { k: "패키지명", v: "com.kakao.talk (동일 패키지, 다른 UserHandle)" },
        { k: "권장 운영법", v: "메인=개인용(필터 제외), 듀얼=봇 전용" },
        { k: "주의 사항", v: "방 이름 중복 시 핸들 미분기하면 오답장 발생" }
      ],
      lanes: [
        {
          sourceTag: "메인 (User 0)",
          sourceLabel: "개인·업무 계정",
          sourceSub: "UserHandle: 0",
          botTag: "메신저봇R",
          botLabel: "sbn.getUser()",
          botSub: "handle == 0",
          targetTag: "GAS 분기 A",
          targetLabel: "개인 비서",
          targetSub: "개인 캘린더"
        },
        {
          sourceTag: "듀얼 (User 95)",
          sourceLabel: "봇 전용 부계정",
          sourceSub: "UserHandle: 95",
          botTag: "메신저봇R",
          botLabel: "sbn.getUser()",
          botSub: "handle == 95",
          targetTag: "GAS 분기 B",
          targetLabel: "단톡방 비서",
          targetSub: "공용 시트"
        }
      ],
      telemetry: [
        "메인 카톡(User 0) 또는 듀얼 카톡(User 95)에서 상단 푸시 알림이 발생합니다.",
        "메신저봇R의 onNotificationPosted(sbn)가 패키지명과 UserHandle을 추출합니다.",
        "추출된 userHandle 값을 payload.userHandle에 담아 GAS 웹훅으로 전송합니다.",
        "GAS가 0번(개인)과 95번(봇 전용)을 구분해 각기 다른 Gemini 역할을 호출합니다.",
        "해당 sbn 객체에 연결된 알림 답장 액션으로 응답을 정확히 되돌립니다."
      ],
      codeTitle: "sbn.getUser() 핸들 기반 듀얼 메신저 분기 코드",
      code: [
        "const bot = BotManager.getCurrentBot();",
        "bot.addListener(Event.NOTIFICATION_POSTED, function (sbn, sm) {",
        "  if (sbn.getPackageName() !== \"com.kakao.talk\") return;",
        "  const userHandle = Number(sbn.getUser().hashCode());",
        "  const accountRole = (userHandle === 0) ? \"main\" : \"dual\";",
        "  const msg = String(sbn.getNotification().extras.getString(\"android.text\") || \"\");",
        "  if (!msg.startsWith(\"!\")) return;",
        "  // accountRole(\"main\" | \"dual\")을 GAS payload에 포함해 전송",
        "});"
      ].join("\n"),
      checklist: [
        "갤럭시 설정 > 유용한 기능 > 듀얼 메신저에서 카카오톡 활성화",
        "듀얼 카카오톡(주황색 고리 배지)에 별도 번호 부계정 로그인",
        "메신저봇R 최신 버전(GitHub 릴리즈)에서 sbn.getUser() 로그 확인",
        "개인 본계정은 봇 응답 제외(또는 특정 방 화이트리스트) 처리",
        "듀얼 카톡 알림 설정 [이름 + 메시지] 및 배터리 제한 없음 적용"
      ],
      dialogSteps: [
        "1단계: 갤럭시 설정 > 유용한 기능 > 듀얼 메신저에서 카카오톡 스위치를 켭니다.",
        "2단계: 생성된 두 번째 카카오톡에 알뜰폰·투넘버 등으로 만든 부계정을 로그인합니다.",
        "3단계: 메신저봇R 스크립트에서 onNotificationPosted 리스너로 sbn.getUser().hashCode() 값을 출력해 확인합니다.",
        "4단계: 본계정 알림은 무시하거나 별도 웹훅으로 돌리고, 듀얼 계정 핸들만 봇 로직에 연결합니다."
      ]
    },
    multiroom: {
      id: "multiroom",
      badge: "방안 C · 단일 계정 다중 방 분기형",
      category: "no-extra-sim",
      title: "추가 번호 없이 1개 봇 계정을 N개 단톡방에 초대해 분기",
      cardHeadline: "방별 역할 분리가 목적이면 추가 번호 없이 room 분기가 정답입니다",
      cardSummaryClauses: [
        "부계정 1개만 운영하면서 여러 단톡방에 초대한 뒤",
        "GAS에서 room 이름으로 프롬프트와 캘린더를 자동 전환합니다."
      ],
      specs: [
        { label: "추가 유심", val: "0개 (불필요)" },
        { label: "메모리 부하", val: "최소 (1세트)" },
        { label: "확장성", val: "단톡방 N개" }
      ],
      structureClauses: [
        "공기계 1대에 카카오톡 부계정 1개와 메신저봇R 1개만 가볍게 상주시키고",
        "이 계정을 역할이 다른 여러 단체 채팅방에 참여시킵니다.",
        "GAS 백엔드가 payload.room 맵을 조회해 방별 시스템 프롬프트와 캘린더를 전환합니다."
      ],
      kvPairs: [
        { k: "핵심 식별자", v: "room (채팅방 이름) + sender (발신자)" },
        { k: "유심 비용", v: "0원 (기존 부계정 1개로 N개 방 응대)" },
        { k: "기기 요구 사양", v: "Android 7.0+ 구형 공기계도 안정 구동" },
        { k: "주의 사항", v: "단톡방 이름 중복 금지 및 방별 알림 켜기" }
      ],
      lanes: [
        {
          sourceTag: "스터디방",
          sourceLabel: "room: AI스터디방",
          sourceSub: "단일 봇 참여",
          botTag: "메신저봇R",
          botLabel: "room 첨부",
          botSub: "AI스터디방",
          targetTag: "GAS 매핑",
          targetLabel: "스터디 캘린더",
          targetSub: "일정·검색"
        },
        {
          sourceTag: "회비관리방",
          sourceLabel: "room: 회비관리방",
          sourceSub: "동일 봇 참여",
          botTag: "메신저봇R",
          botLabel: "room 첨부",
          botSub: "회비관리방",
          targetTag: "GAS 매핑",
          targetLabel: "회계 시트",
          targetSub: "정산·장부"
        }
      ],
      telemetry: [
        "동일한 봇 계정이 참여 중인 여러 단톡방 중 하나에서 명령어가 입력됩니다.",
        "메신저봇R이 방 이름(room)과 발신자(sender)를 파싱해 JSON 페이로드를 생성합니다.",
        "하나의 GAS 웹 앱 엔드포인트가 room 값에 따라 ROOM_CONFIG 매핑을 조회합니다.",
        "매핑된 전용 캘린더 ID 또는 구글 시트 ID를 바인딩해 Gemini 도구를 실행합니다.",
        "메신저봇R의 replier.reply()가 정확히 해당 단톡방 세션으로 답장을 전송합니다."
      ],
      codeTitle: "GAS 백엔드 room 기반 다중 역할 라우팅 코드",
      code: [
        "const ROOM_CONFIG = {",
        "  \"AI스터디방\": { calendarId: \"study@group.calendar.google.com\", role: \"스터디 일정 비서\" },",
        "  \"회비관리방\": { sheetId: \"1AbCdEf...\", role: \"모임 회비 정산 비서\" }",
        "};",
        "function doPost(e) {",
        "  const data = JSON.parse(e.postData.contents);",
        "  const cfg = ROOM_CONFIG[data.room] || { role: \"범용 AI 비서\" };",
        "  return ContentService.createTextOutput(JSON.stringify({ answer: callGeminiWithTools(data.query, cfg) }))",
        "    .setMimeType(ContentService.MimeType.JSON);",
        "}"
      ].join("\n"),
      checklist: [
        "1개의 봇 부계정을 운영할 모든 단톡방에 초대",
        "방 이름이 겹치지 않도록 고유 단톡방 이름 지정",
        "각 단톡방 우측 상단 메뉴에서 알림 켜기 확인 (무음방 감지 불가)",
        "GAS ROOM_CONFIG 객체에 방 이름별 캘린더·시트 ID 매핑",
        "알 수 없는 방에서 호출 시 기본(default) 또는 차단 응답 설정"
      ],
      dialogSteps: [
        "1단계: 공기계에 카카오톡 부계정 1개와 메신저봇R 1개만 깔끔하게 설치합니다.",
        "2단계: 해당 봇 계정을 역할을 나눌 여러 단톡방(예: 스터디방, 회비방)에 모두 초대합니다.",
        "3단계: 메신저봇R에서 room 인자를 그대로 GAS 웹훅 JSON에 실어 보냅니다.",
        "4단계: GAS의 ROOM_CONFIG 매핑 테이블에서 data.room에 따라 캘린더, 시트, 프롬프트를 분기합니다."
      ]
    },
    official: {
      id: "official",
      badge: "방안 D · 공식 카카오 비즈니스 API",
      category: "enterprise",
      title: "공기계·비공식 봇을 제거한 MOA-Mini R5 준수 서버리스 파이프라인",
      cardHeadline: "기업·병원·MOA-Mini 실무는 공식 비즈니스 채널 API로 전환합니다",
      cardSummaryClauses: [
        "MOA-Mini 헌법 R5는 비공식 카카오톡 봇을 금지하므로",
        "공식 채널 웹훅과 대화 .txt 내보내기 파이프라인만 허용됩니다."
      ],
      specs: [
        { label: "공기계", val: "불필요 (0대)" },
        { label: "정지 위험", val: "0% (공식 API)" },
        { label: "MOA-Mini R5", val: "완벽 준수" }
      ],
      structureClauses: [
        "물리 스마트폰 대신 카카오 비즈니스 채널의 공식 스킬 서버 웹훅을 연결하고",
        "HMAC 서명 검증과 3D 권한 필터(Role x EntityScope x Sensitivity)를 거쳐",
        "L0_BRONZE_PHI 노출 없이 안전한 Silver/Gold 데이터와 Gemini 응답을 반환합니다."
      ],
      kvPairs: [
        { k: "핵심 식별자", v: "카카오 채널 ID + botUserKey + 서명 헤더" },
        { k: "데이터 수집 대안", v: "공식 카톡 대화 .txt 내보내기 파서" },
        { k: "보안 규격", v: "PHI 무노출(R2) · 비공식 봇 금지(R5)" },
        { k: "가용성", v: "365일 클라우드 무중단" }
      ],
      lanes: [
        {
          sourceTag: "비즈니스 채널",
          sourceLabel: "공식 스킬 요청",
          sourceSub: "HTTPS Webhook",
          botTag: "MOA 게이트웨이",
          botLabel: "3D Authz + PHI",
          botSub: "kakao.py",
          targetTag: "결정론적 엔진",
          targetLabel: "DuckDB + Gemini",
          targetSub: "SHA-256 감사"
        },
        {
          sourceTag: "단톡방 분석",
          sourceLabel: "공식 .txt 파일",
          sourceSub: "수동·정기 적재",
          botTag: "PHI 가명화",
          botLabel: "L0 -> Silver",
          botSub: "HMAC 토큰화",
          targetTag: "검색·리포트",
          targetLabel: "아카이브·요약",
          targetSub: "Zero-PHI"
        }
      ],
      telemetry: [
        "카카오톡 채널 사용자가 메시지를 보내면 카카오 서버가 공식 HTTPS 웹훅을 발송합니다.",
        "MOA-Mini 게이트웨이가 서명 검증 및 3D 권한·PHI 스캔(fail-closed)을 수행합니다.",
        "비공식 단말기 없이 서버 간 통신으로 안정적인 컨텍스트 라우팅이 이뤄집니다.",
        "결정론적 DuckDB 조회 결과 또는 안전한 요약 도구가 Gemini와 결합됩니다.",
        "카카오 오픈빌더 v2.0 JSON 응답 규격으로 사용자에게 즉시 회신됩니다."
      ],
      codeTitle: "공식 카카오 스킬 서버 및 MOA-Mini R5 경계 패턴",
      code: [
        "from apps.connectors.kakao import handle_kakao_biz_webhook",
        "from apps.core.phi_gate import scan_text_for_phi",
        "",
        "def on_kakao_skill_request(payload: dict, signature: str) -> dict:",
        "    raw_utterance = payload.get(\"userRequest\", {}).get(\"utterance\", \"\")",
        "    if scan_text_for_phi(raw_utterance):",
        "        return {\"version\": \"2.0\", \"template\": {\"outputs\": [{\"simpleText\": {\"text\": \"민감정보는 처리할 수 없습니다.\"}}]}}",
        "    return handle_kakao_biz_webhook(payload)"
      ].join("\n"),
      checklist: [
        "카카오 비즈니스 채널 개설 및 챗봇 관리자센터 스킬 URL 등록",
        "MOA-Mini 게이트웨이에서 HMAC 서명 검증 및 PHI 스캔(R2) 활성화",
        "단톡방 히스토리 분석은 공식 대화 내보내기(.txt) 파서 사용",
        "개인·비공식 공기계 봇 연동 프로세스 전사 환경에서 완전 배제",
        "감사 로그(R10 SHA-256 체인)에 웹훅 처리 이력 기록 확인"
      ],
      dialogSteps: [
        "1단계: 카카오 비즈니스 채널을 생성하고 챗봇 관리자센터에서 공식 스킬 서버 URL을 등록합니다.",
        "2단계: 공기계와 메신저봇R 대신 apps/connectors/kakao.py의 공식 웹훅 핸들러로 연결합니다.",
        "3단계: 단톡방 대화 요약이 필요하다면 카카오톡 '대화 내용 내보내기(.txt)' 파일을 적재합니다.",
        "4단계: 모든 입출력 경계에 PHI 스캔(R2)과 3D 권한 검증(R1)을 강제해 운영 안전성을 확보합니다."
      ]
    }
  };

  var state = {
    view: "overview",
    demo: "calendar",
    goal: "isolated",
    howtoIdx: 0,
    mode: "isolated",
    step: 0,
    paused: false,
    bpTab: "structure",
    filter: "all",
    search: "",
    viewStatus: "ready",
    checkedByMode: {
      isolated: [true, true, false, false, false],
      dual: [true, false, false, false, false],
      multiroom: [true, true, true, false, false],
      official: [true, true, false, false, false]
    },
    dialogMode: "isolated"
  };

  var lastDialogTrigger = null;
  var simTimer = null;
  var prefersReduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var val = attrs[k];
        if (val === undefined || val === null) return;
        if (k === "className") {
          node.className = val;
        } else if (k === "textContent") {
          node.textContent = val;
        } else if (k === "hidden") {
          node.hidden = Boolean(val);
        } else {
          node.setAttribute(k, String(val));
        }
      });
    }
    if (children) {
      var list = Array.isArray(children) ? children : [children];
      list.forEach(function (child) {
        if (child === null || child === undefined) return;
        if (typeof child === "string") {
          node.appendChild(document.createTextNode(child));
        } else {
          node.appendChild(child);
        }
      });
    }
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function buildClauseGroup(clauses, extraClass) {
    var cls = extraClass ? "clause-group " + extraClass : "clause-group";
    return el(
      "div",
      { className: cls },
      clauses.map(function (line, idx) {
        return el("span", {
          className: idx === 0 ? "clause clause--lead" : "clause",
          textContent: line
        });
      })
    );
  }

  function switchView(viewId) {
    if (!VIEW_META[viewId]) return;
    state.view = viewId;
    var meta = VIEW_META[viewId];
    var idx = VIEW_ORDER.indexOf(viewId) + 1;

    document.querySelectorAll("[data-view-panel]").forEach(function (panel) {
      panel.hidden = panel.getAttribute("data-view-panel") !== viewId;
    });

    document.querySelectorAll("[data-view]").forEach(function (btn) {
      if (btn.getAttribute("data-view") === viewId) {
        btn.setAttribute("aria-current", "page");
      } else {
        btn.removeAttribute("aria-current");
      }
    });

    document.getElementById("stage-kicker").textContent = meta.kicker;
    document.getElementById("stage-headline").textContent = meta.headline;
    var subRoot = document.getElementById("stage-subline");
    clearNode(subRoot);
    subRoot.appendChild(el("span", { className: "clause", textContent: meta.subline }));

    document.getElementById("footer-slide-status").textContent =
      "화면 " + idx + " / " + VIEW_ORDER.length + " · " + meta.label + " (방향키 ←/→ 또는 상단 탭 전환)";
  }

  function renderOverview() {
    var miniRail = document.getElementById("overview-mini-rail");
    var miniTel = document.getElementById("overview-mini-telemetry");
    if (!miniRail || !miniTel) return;

    clearNode(miniRail);
    MINI_LABELS.forEach(function (lbl, idx) {
      miniRail.appendChild(
        el("div", {
          className: "mini-node",
          "data-active": idx === state.step ? "true" : "false",
          textContent: lbl
        })
      );
    });

    clearNode(miniTel);
    miniTel.appendChild(
      el("span", {
        className: "clause clause--em",
        textContent: STEP_LABELS[state.step]
      })
    );
    miniTel.appendChild(
      el("span", {
        className: "clause",
        textContent: PRINCIPLE_DEMOS[state.demo].nodes[state.step].desc
      })
    );

    document.querySelectorAll("[data-quick-mode]").forEach(function (btn) {
      btn.setAttribute("aria-pressed", btn.getAttribute("data-quick-mode") === state.mode ? "true" : "false");
    });
  }

  function renderPrinciple() {
    var demo = PRINCIPLE_DEMOS[state.demo];
    var flowRoot = document.getElementById("principle-flow-root");
    var userCard = document.getElementById("principle-user-card");
    var aiCard = document.getElementById("principle-ai-card");
    if (!flowRoot || !userCard || !aiCard) return;

    document.querySelectorAll("[data-demo]").forEach(function (btn) {
      btn.setAttribute("aria-pressed", btn.getAttribute("data-demo") === state.demo ? "true" : "false");
    });

    clearNode(flowRoot);
    demo.nodes.forEach(function (node, idx) {
      flowRoot.appendChild(
        el("div", {
          className: "principle-node",
          "data-active": idx === state.step ? "true" : "false"
        }, [
          el("span", { className: "principle-node__step", textContent: node.step }),
          el("span", { className: "principle-node__title", textContent: node.title }),
          el("span", { className: "principle-node__desc", textContent: node.desc })
        ])
      );
    });

    clearNode(userCard);
    userCard.appendChild(el("span", { className: "chip", textContent: demo.userLabel }));
    userCard.appendChild(el("h2", { className: "card__title", textContent: demo.userText }));
    userCard.appendChild(
      buildClauseGroup([
        "단톡방에서 '!' 접두어로 자연어 명령을 입력하면",
        "공기계 상단 푸시 알림으로 메시지가 수신됩니다."
      ])
    );

    clearNode(aiCard);
    aiCard.appendChild(el("span", { className: "chip chip--gold", textContent: demo.aiLabel }));
    aiCard.appendChild(el("h2", { className: "card__title", textContent: demo.aiText }));
    aiCard.appendChild(
      buildClauseGroup([
        "GAS를 통해 Gemini가 실제 도구를 실행한 뒤",
        "RemoteInput 알림 답장 기능으로 방에 회신합니다."
      ])
    );
  }

  function renderPrereqCalc() {
    var goal = PREREQ_GOALS[state.goal];
    var root = document.getElementById("prereq-calc-root");
    if (!root || !goal) return;

    document.querySelectorAll("[data-goal]").forEach(function (btn) {
      btn.setAttribute("aria-pressed", btn.getAttribute("data-goal") === state.goal ? "true" : "false");
    });

    clearNode(root);
    goal.items.forEach(function (item) {
      root.appendChild(
        el("article", { className: "calc-tile" }, [
          el("span", { className: "calc-tile__label", textContent: item.label }),
          el("strong", { className: "calc-tile__value", textContent: item.value }),
          el("span", { className: "calc-tile__sub", textContent: item.sub })
        ])
      );
    });
  }

  function renderHowto() {
    var navRoot = document.getElementById("howto-steps-nav");
    var detailRoot = document.getElementById("howto-detail-root");
    if (!navRoot || !detailRoot) return;

    clearNode(navRoot);
    HOWTO_STEPS.forEach(function (stepObj, idx) {
      navRoot.appendChild(
        el("button", {
          type: "button",
          className: "btn howto-step-btn",
          "data-howto-idx": String(idx),
          "aria-pressed": idx === state.howtoIdx ? "true" : "false"
        }, [
          el("span", { className: "principle-node__step", textContent: stepObj.kicker }),
          el("span", { className: "principle-node__title", textContent: stepObj.title })
        ])
      );
    });

    var current = HOWTO_STEPS[state.howtoIdx];
    clearNode(detailRoot);
    detailRoot.appendChild(el("span", { className: "chip chip--gold", textContent: current.kicker }));
    detailRoot.appendChild(el("h2", { className: "card__title", textContent: current.title }));
    detailRoot.appendChild(buildClauseGroup(current.summaryClauses));
    detailRoot.appendChild(
      el(
        "ol",
        { className: "howto-steps-ol" },
        current.actions.map(function (act) {
          return el("li", { className: "howto-steps-li", textContent: act });
        })
      )
    );
    detailRoot.appendChild(
      el("div", { className: "notice-banner" }, [
        el("strong", { textContent: current.warningTitle }),
        el("span", { textContent: current.warningText })
      ])
    );

    var prevBtn = el("button", {
      type: "button",
      className: "btn btn--compact",
      "data-howto-idx": String(Math.max(0, state.howtoIdx - 1)),
      textContent: "이전 단계"
    });
    if (state.howtoIdx === 0) prevBtn.setAttribute("disabled", "disabled");

    var nextBtn = el("button", {
      type: "button",
      className: "btn btn--compact",
      "data-howto-idx": String(Math.min(HOWTO_STEPS.length - 1, state.howtoIdx + 1)),
      textContent: "다음 단계"
    });
    if (state.howtoIdx === HOWTO_STEPS.length - 1) nextBtn.setAttribute("disabled", "disabled");

    detailRoot.appendChild(el("div", { className: "toolbar no-print" }, [prevBtn, nextBtn]));
  }

  function renderSimulator() {
    var data = ARCH_MODES[state.mode];
    var deckRoot = document.getElementById("deck-root");
    var badge = document.getElementById("stage-mode-badge");
    var title = document.getElementById("stage-mode-title");
    var lanesRoot = document.getElementById("arch-lanes-root");
    var stepsRoot = document.getElementById("pipeline-steps-root");
    var telRoot = document.getElementById("sim-telemetry-root");

    deckRoot.setAttribute("data-sim-paused", state.paused || prefersReduced ? "true" : "false");
    badge.textContent = data.badge;
    title.textContent = data.title;

    var toggleBtn = document.querySelector('[data-action="toggle-sim"]');
    if (toggleBtn) {
      toggleBtn.textContent = state.paused ? "패킷 흐름 재생" : "패킷 흐름 일시정지";
      toggleBtn.setAttribute("aria-pressed", state.paused ? "true" : "false");
    }

    document.querySelectorAll("[data-mode]").forEach(function (btn) {
      btn.setAttribute("aria-pressed", btn.getAttribute("data-mode") === state.mode ? "true" : "false");
    });

    document.querySelectorAll("[data-step]").forEach(function (btn) {
      btn.setAttribute("aria-pressed", Number(btn.getAttribute("data-step")) === state.step ? "true" : "false");
    });

    clearNode(lanesRoot);
    data.lanes.forEach(function (lane, laneIdx) {
      var highlightSource = state.step === 0;
      var highlightBot = state.step === 1 || state.step === 4;
      var highlightTarget = state.step === 2 || state.step === 3;
      var packetCls = laneIdx % 2 === 1 ? "lane-packet lane-packet--delayed" : "lane-packet";

      lanesRoot.appendChild(
        el("div", { className: "arch-lane" }, [
          el("div", { className: "arch-node", "data-highlighted": highlightSource ? "true" : "false" }, [
            el("span", { className: "arch-node__tag", textContent: lane.sourceTag }),
            el("span", { className: "arch-node__label", textContent: lane.sourceLabel }),
            el("span", { className: "arch-node__sub", textContent: lane.sourceSub })
          ]),
          el("div", { className: "lane-track", "aria-hidden": "true" }, [
            el("span", { className: "lane-rail" }),
            el("span", { className: packetCls })
          ]),
          el("div", { className: "arch-node", "data-highlighted": highlightBot ? "true" : "false" }, [
            el("span", { className: "arch-node__tag", textContent: lane.botTag }),
            el("span", { className: "arch-node__label", textContent: lane.botLabel }),
            el("span", { className: "arch-node__sub", textContent: lane.botSub })
          ]),
          el("div", { className: "lane-track", "aria-hidden": "true" }, [
            el("span", { className: "lane-rail" }),
            el("span", { className: packetCls })
          ]),
          el("div", { className: "arch-node", "data-highlighted": highlightTarget ? "true" : "false" }, [
            el("span", { className: "arch-node__tag", textContent: lane.targetTag }),
            el("span", { className: "arch-node__label", textContent: lane.targetLabel }),
            el("span", { className: "arch-node__sub", textContent: lane.targetSub })
          ])
        ])
      );
    });

    clearNode(stepsRoot);
    STEP_LABELS.forEach(function (label, idx) {
      stepsRoot.appendChild(
        el("div", {
          className: "pipeline-step",
          "data-active": idx === state.step ? "true" : "false",
          textContent: label
        })
      );
    });

    clearNode(telRoot);
    telRoot.appendChild(
      el("span", { textContent: STEP_LABELS[state.step] + " — " + data.telemetry[state.step] })
    );
  }

  function renderCardsTab(root) {
    var filterBar = el("div", { className: "toolbar no-print" }, [
      el("button", { type: "button", className: "btn btn--compact filter-btn", "data-filter": "all", "aria-pressed": state.filter === "all" ? "true" : "false", textContent: "전체 (4)" }),
      el("button", { type: "button", className: "btn btn--compact filter-btn", "data-filter": "multi-account", "aria-pressed": state.filter === "multi-account" ? "true" : "false", textContent: "다계정" }),
      el("button", { type: "button", className: "btn btn--compact filter-btn", "data-filter": "no-extra-sim", "aria-pressed": state.filter === "no-extra-sim" ? "true" : "false", textContent: "무유심" }),
      el("button", { type: "button", className: "btn btn--compact filter-btn", "data-filter": "enterprise", "aria-pressed": state.filter === "enterprise" ? "true" : "false", textContent: "공식 R5" }),
      el("button", { type: "button", className: "btn btn--compact", "data-action": "simulate-error", textContent: "예외 점검" })
    ]);

    var searchInput = el("input", {
      id: "method-search",
      className: "ctl",
      type: "search",
      value: state.search,
      placeholder: "키워드 검색 (보안폴더, sbn, room, R5)",
      "aria-label": "구현 방식 키워드 검색",
      "data-ime-safe": "true"
    });
    searchInput.addEventListener("input", function (ev) {
      if (ev.isComposing || ev.keyCode === 229) return;
      state.search = searchInput.value;
      state.viewStatus = "ready";
      renderBlueprint();
    });
    searchInput.addEventListener("compositionend", function () {
      state.search = searchInput.value;
      state.viewStatus = "ready";
      renderBlueprint();
    });

    root.appendChild(filterBar);
    root.appendChild(searchInput);

    if (state.viewStatus === "loading") {
      root.appendChild(
        el("div", { className: "state-box", "aria-busy": "true" }, [
          el("strong", { textContent: "아키텍처 조건을 필터링하는 중입니다..." }),
          el("span", { textContent: "잠시 후 선택된 기준에 맞는 카드가 표시됩니다." })
        ])
      );
      return;
    }

    if (state.viewStatus === "error") {
      root.appendChild(
        el("div", { className: "state-box state-box--error" }, [
          el("strong", { textContent: "카드 목록 조회 중 예외 상태가 시뮬레이션되었습니다." }),
          el("button", { type: "button", className: "btn btn--compact", "data-action": "recover-error", textContent: "상태 복구 및 재시도" })
        ])
      );
      return;
    }

    var q = state.search.trim().toLowerCase();
    var keys = Object.keys(ARCH_MODES).filter(function (k) {
      var item = ARCH_MODES[k];
      if (state.filter !== "all" && item.category !== state.filter) return false;
      if (!q) return true;
      return [item.badge, item.title, item.cardHeadline, item.cardSummaryClauses.join(" "), item.code]
        .join(" ")
        .toLowerCase()
        .indexOf(q) !== -1;
    });

    if (keys.length === 0) {
      root.appendChild(
        el("div", { className: "state-box" }, [
          el("strong", { textContent: "일치하는 구현 방식이 없습니다." }),
          el("button", { type: "button", className: "btn btn--compact", "data-action": "reset-filters", textContent: "필터 초기화" })
        ])
      );
      return;
    }

    var grid = el("div", { className: "method-grid-compact" });
    keys.forEach(function (k) {
      var item = ARCH_MODES[k];
      var isSelected = state.mode === k;
      grid.appendChild(
        el("article", { className: "method-card", "data-selected": isSelected ? "true" : "false" }, [
          el("span", { className: isSelected ? "chip chip--gold" : "chip", textContent: item.badge }),
          el("strong", { textContent: item.cardHeadline }),
          buildClauseGroup(item.cardSummaryClauses),
          el("div", { className: "toolbar no-print" }, [
            el("button", {
              type: "button",
              className: "btn btn--compact",
              "data-mode": k,
              "aria-pressed": isSelected ? "true" : "false",
              textContent: isSelected ? "적용됨" : "배선 적용"
            }),
            el("button", {
              type: "button",
              className: "btn btn--compact",
              "data-open-detail": k,
              textContent: "상세 절차"
            })
          ])
        ])
      );
    });
    root.appendChild(grid);
  }

  function renderBlueprint() {
    var data = ARCH_MODES[state.mode];
    var root = document.getElementById("blueprint-body-root");
    if (!root) return;

    document.querySelectorAll("[data-bp-tab]").forEach(function (btn) {
      btn.setAttribute("aria-pressed", btn.getAttribute("data-bp-tab") === state.bpTab ? "true" : "false");
    });

    clearNode(root);

    if (state.bpTab === "structure") {
      root.appendChild(el("div", { className: "card" }, [buildClauseGroup(data.structureClauses)]));
      root.appendChild(
        el(
          "div",
          { className: "spec-kv-grid" },
          data.kvPairs.map(function (kv) {
            return el("div", { className: "spec-kv" }, [
              el("span", { className: "spec-kv__k", textContent: kv.k }),
              el("span", { className: "spec-kv__v", textContent: kv.v })
            ]);
          })
        )
      );
      root.appendChild(
        el("div", { className: "toolbar no-print" }, [
          el("button", { type: "button", className: "btn btn--compact", "data-open-detail": state.mode, textContent: "상세 구축 절차 모달 열기" })
        ])
      );
      return;
    }

    if (state.bpTab === "cards") {
      renderCardsTab(root);
      return;
    }

    if (state.bpTab === "code") {
      root.appendChild(
        el("div", { className: "toolbar" }, [
          el("strong", { textContent: data.codeTitle }),
          el("span", { className: "chip chip--ok", id: "copy-status", textContent: "복사 준비" }),
          el("button", { type: "button", className: "btn btn--compact", "data-action": "copy-code", textContent: "스크립트 복사" })
        ])
      );
      root.appendChild(el("pre", { className: "code-block" }, [el("code", { textContent: data.code })]));
      return;
    }

    var checks = state.checkedByMode[state.mode];
    var doneCount = checks.filter(Boolean).length;
    var pct = Math.round((doneCount / checks.length) * 100);

    root.appendChild(
      el("div", { className: "toolbar" }, [
        el("strong", { textContent: "구축 완료율 (" + doneCount + " / " + checks.length + ")" }),
        el("span", { className: "chip chip--gold", textContent: pct + "%" })
      ])
    );
    root.appendChild(
      el("div", { className: "progress-track", role: "progressbar", "aria-valuenow": pct, "aria-valuemin": "0", "aria-valuemax": "100" }, [
        el("div", { className: "progress-fill", "data-progress": String(pct) })
      ])
    );
    data.checklist.forEach(function (itemText, idx) {
      var isChecked = Boolean(checks[idx]);
      root.appendChild(
        el("button", {
          type: "button",
          className: "btn checklist-item",
          "data-check-idx": String(idx),
          "aria-pressed": isChecked ? "true" : "false",
          textContent: (isChecked ? "[완료] " : "[대기] ") + itemText
        })
      );
    });
  }

  function openDetailDialog(modeKey, triggerEl) {
    var dialog = document.getElementById("detail-dialog");
    var data = ARCH_MODES[modeKey];
    if (!dialog || !data) return;

    state.dialogMode = modeKey;
    lastDialogTrigger = triggerEl || null;

    document.getElementById("dialog-badge").textContent = data.badge;
    document.getElementById("dialog-title").textContent = data.title;

    var summaryRoot = document.getElementById("dialog-summary");
    clearNode(summaryRoot);
    summaryRoot.appendChild(buildClauseGroup(data.cardSummaryClauses));

    var stepsRoot = document.getElementById("dialog-steps");
    clearNode(stepsRoot);
    data.dialogSteps.forEach(function (stepText) {
      stepsRoot.appendChild(el("li", { className: "dialog-step", textContent: stepText }));
    });

    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    }
  }

  function closeDetailDialog() {
    var dialog = document.getElementById("detail-dialog");
    if (dialog && dialog.open) {
      dialog.close();
    }
    if (lastDialogTrigger && typeof lastDialogTrigger.focus === "function") {
      lastDialogTrigger.focus();
      lastDialogTrigger = null;
    }
  }

  function selectMode(modeKey) {
    if (!ARCH_MODES[modeKey]) return;
    state.mode = modeKey;
    renderOverview();
    renderSimulator();
    renderBlueprint();
  }

  function startSimTimer() {
    stopSimTimer();
    if (state.paused || prefersReduced || document.hidden) return;
    simTimer = window.setInterval(function () {
      state.step = (state.step + 1) % STEP_LABELS.length;
      renderOverview();
      renderPrinciple();
      renderSimulator();
    }, 1800);
  }

  function stopSimTimer() {
    if (simTimer !== null) {
      window.clearInterval(simTimer);
      simTimer = null;
    }
  }

  function bindEvents() {
    document.addEventListener("click", function (ev) {
      var target = ev.target.closest("button, a[data-view-jump]");
      if (!target) return;

      var viewAttr = target.getAttribute("data-view") || target.getAttribute("data-view-jump");
      if (viewAttr) {
        if (target.tagName === "A") ev.preventDefault();
        switchView(viewAttr);
        return;
      }

      var quickMode = target.getAttribute("data-quick-mode");
      if (quickMode) {
        selectMode(quickMode);
        return;
      }

      var demoAttr = target.getAttribute("data-demo");
      if (demoAttr && PRINCIPLE_DEMOS[demoAttr]) {
        state.demo = demoAttr;
        renderOverview();
        renderPrinciple();
        return;
      }

      var goalAttr = target.getAttribute("data-goal");
      if (goalAttr && PREREQ_GOALS[goalAttr]) {
        state.goal = goalAttr;
        renderPrereqCalc();
        return;
      }

      var howtoAttr = target.getAttribute("data-howto-idx");
      if (howtoAttr !== null) {
        state.howtoIdx = Number(howtoAttr);
        renderHowto();
        return;
      }

      var modeAttr = target.getAttribute("data-mode");
      if (modeAttr) {
        selectMode(modeAttr);
        return;
      }

      var detailAttr = target.getAttribute("data-open-detail");
      if (detailAttr) {
        openDetailDialog(detailAttr, target);
        return;
      }

      var stepAttr = target.getAttribute("data-step");
      if (stepAttr !== null) {
        state.step = Number(stepAttr);
        renderOverview();
        renderPrinciple();
        renderSimulator();
        return;
      }

      var bpTab = target.getAttribute("data-bp-tab");
      if (bpTab) {
        state.bpTab = bpTab;
        renderBlueprint();
        return;
      }

      var checkIdx = target.getAttribute("data-check-idx");
      if (checkIdx !== null) {
        var idx = Number(checkIdx);
        var arr = state.checkedByMode[state.mode];
        arr[idx] = !arr[idx];
        renderBlueprint();
        return;
      }

      var filterAttr = target.getAttribute("data-filter");
      if (filterAttr) {
        state.filter = filterAttr;
        state.viewStatus = "ready";
        renderBlueprint();
        return;
      }

      var action = target.getAttribute("data-action");
      if (action === "prev-view") {
        var prevIdx = (VIEW_ORDER.indexOf(state.view) - 1 + VIEW_ORDER.length) % VIEW_ORDER.length;
        switchView(VIEW_ORDER[prevIdx]);
        return;
      }

      if (action === "next-view") {
        var nextIdx = (VIEW_ORDER.indexOf(state.view) + 1) % VIEW_ORDER.length;
        switchView(VIEW_ORDER[nextIdx]);
        return;
      }

      if (action === "toggle-sim") {
        state.paused = !state.paused;
        renderSimulator();
        startSimTimer();
        return;
      }

      if (action === "toggle-theme") {
        var root = document.documentElement;
        var nextDark = root.getAttribute("data-theme") !== "dark";
        root.setAttribute("data-theme", nextDark ? "dark" : "light");
        target.setAttribute("aria-pressed", nextDark ? "true" : "false");
        target.textContent = nextDark ? "TU 라이트" : "MARTH 다크";
        return;
      }

      if (action === "toggle-contrast") {
        var htmlEl = document.documentElement;
        var nextHigh = htmlEl.getAttribute("data-contrast") !== "high";
        htmlEl.setAttribute("data-contrast", nextHigh ? "high" : "normal");
        target.setAttribute("aria-pressed", nextHigh ? "true" : "false");
        return;
      }

      if (action === "print-doc") {
        window.print();
        return;
      }

      if (action === "copy-code") {
        var codeText = ARCH_MODES[state.mode].code;
        var statusEl = document.getElementById("copy-status");
        target.setAttribute("aria-busy", "true");
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          navigator.clipboard.writeText(codeText).then(
            function () {
              target.removeAttribute("aria-busy");
              if (statusEl) statusEl.textContent = "클립보드 복사 완료";
            },
            function () {
              target.removeAttribute("aria-busy");
              if (statusEl) statusEl.textContent = "복사 권한 제한됨";
            }
          );
        } else {
          target.removeAttribute("aria-busy");
          if (statusEl) statusEl.textContent = "수동 복사 사용";
        }
        return;
      }

      if (action === "simulate-error") {
        state.viewStatus = "loading";
        renderBlueprint();
        window.setTimeout(function () {
          state.viewStatus = "error";
          renderBlueprint();
        }, 280);
        return;
      }

      if (action === "recover-error" || action === "reset-filters") {
        state.viewStatus = "ready";
        state.filter = "all";
        state.search = "";
        renderBlueprint();
        return;
      }

      if (action === "apply-dialog-mode") {
        var modeToApply = state.dialogMode;
        closeDetailDialog();
        selectMode(modeToApply);
        switchView("simulator");
        return;
      }

      if (target.hasAttribute("data-dialog-close")) {
        closeDetailDialog();
      }
    });

    document.addEventListener("keydown", function (ev) {
      if (ev.isComposing || ev.keyCode === 229) return;
      var activeTag = document.activeElement ? document.activeElement.tagName : "";
      if (activeTag === "INPUT" || activeTag === "TEXTAREA") return;
      var dialog = document.getElementById("detail-dialog");
      if (dialog && dialog.open) return;

      if (ev.key === "ArrowRight") {
        var nextIdx = (VIEW_ORDER.indexOf(state.view) + 1) % VIEW_ORDER.length;
        switchView(VIEW_ORDER[nextIdx]);
      } else if (ev.key === "ArrowLeft") {
        var prevIdx = (VIEW_ORDER.indexOf(state.view) - 1 + VIEW_ORDER.length) % VIEW_ORDER.length;
        switchView(VIEW_ORDER[prevIdx]);
      }
    });

    var dialog = document.getElementById("detail-dialog");
    if (dialog) {
      dialog.addEventListener("cancel", function (ev) {
        ev.preventDefault();
        closeDetailDialog();
      });
      dialog.addEventListener("click", function (ev) {
        if (ev.target === dialog) {
          closeDetailDialog();
        }
      });
    }

    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        stopSimTimer();
      } else {
        startSimTimer();
      }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindEvents();
    switchView("overview");
    renderOverview();
    renderPrinciple();
    renderPrereqCalc();
    renderSimulator();
    renderBlueprint();
    renderHowto();
    startSimTimer();
  });
})();
