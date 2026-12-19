# ADR-0002: Official-Boundary Messenger Integration & Topic Ceiling

- **Status**: Accepted (2026-12-16)
- **Context**: Company workflows rely on DaouOffice, JANDI, and KakaoTalk. Unofficial KakaoTalk hooking/bots violate terms of service and create account-ban and security risks.
- **Decision**:
  1. **JANDI**: Bi-directional via official Incoming + Outgoing Webhooks on explicit topics and slash commands (`/찾기`, `/기록`, `/요약`, `/피드백`, `/승인목록`), capped by `min(caller_sensitivity, topic_max_sensitivity)`.
  2. **KakaoTalk**: Two-tier official model—(a) 1-click summary+link copy & `.txt` export parser + opt-in download dropzone for existing group chats, (b) official Kakao Biz Channel with 1-time OTP user binding for direct 1:1 executive/clinician Q&A.
  3. **DaouOffice**: IMAP/SMTP mail & approval-notice parser (Level 1 immediate), optional Open API (Level 2).
- **Consequences**: 100% policy-compliant, auditable, zero risk of personal account suspension, while providing direct inbox replies for supported channels.
