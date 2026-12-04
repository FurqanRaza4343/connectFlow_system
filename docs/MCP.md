# ConnectFlow MCP: ChatGPT / Claude / Hermes se workspace chalana

User apne AI app mein ek link add karta hai (`https://<host>/mcp`). App hamare OAuth page par bhejta hai; user wahan login karke workspace aur ijazat chunta hai. Us ke baad agent business setup, WhatsApp number (QR / pairing code), plan, leads aur outreach tools se karta hai. **Password, card aur QR scan sirf insaan karta hai.**

## Kaun si cheez kahan
| Cheez | Kahan | File |
|---|---|---|
| OAuth server (metadata, authorize, token, refresh, DCR, CIMD) | `api` container | `backend/app/routers/oauth.py`, `backend/app/oauth/*` |
| Connected apps, invite codes, pause | `api` | `routers/oauth.py` (`/api/agents*`, `/api/admin/agent-invites`) |
| Agent ke liye allowlist + scope check + audit | `api` | `backend/app/agent_access.py`, `deps.current_ctx` |
| Sirf agents ke routes (setup-status, go-live, pairing code, QR link, approvals, Status draft/edit/brand/autopilot, chat send, chat AI) | `api` | `backend/app/routers/agent.py` |
| Access token (PAT, `cfa_...`) banana + mcp ke liye resolver | `api` | `routers/oauth.py` (`POST /api/agents/tokens`, `POST /internal/agent-token`) |
| MCP server (78 tools, 3 prompts + 2 resources, scope ke hisaab se `tools/list`) | alag `mcp` container (port 8100) | `mcp_server/cf_mcp/*` |
| Consent / approve / QR pages, Settings > AI agents | SPA | `frontend/src/pages/OAuthConsent.tsx`, `AgentLinks.tsx`, `components/AgentsPanel.tsx`, `agentRoute.ts` |
| Routing | Caddy | `infra/Caddyfile.contabo` (`/mcp*` + `/.well-known/oauth-protected-resource*` -> mcp, `/oauth/*` + AS metadata -> api) |

```
AI app --HTTPS--> Caddy --> /mcp ---------> mcp container --(private net, signed assertion 120 s)--> api /api/*
                       \--> /oauth/*, /.well-known/oauth-authorization-server --> api (login, consent, tokens)
```
mcp container ke paas DB nahi. Wo token (ES256 JWT, `aud` = `<host>/mcp`) JWKS se verify karta hai aur api ko apna `X-Agent-Assertion` bhejta hai. Caddy public side se ye header strip karta hai.

## Server par chalane ke liye (`/opt/connectflow/infra/.env`)
```
MCP_ENABLED=true
OAUTH_SIGNING_KEY_B64=<python -m app.oauth.keys se>      # ES256 private key, kabhi chat/git mein nahi
OAUTH_KEY_ID=k1
AGENT_ASSERTION_SECRET=<32+ random chars>                 # api aur mcp dono mein wohi
MCP_SIGNUP_MODE=invite                                    # invite | public
PUBLIC_APP_URL=https://app.example.com         # issuer + audience yahin se bante hain
```
Domain badla to purane tokens/connectors kaam nahi karenge: user ko app mein connector dobara add karna hoga.

## User kaise connect kare (Settings > AI agents mein bhi likha hai)
- **Claude**: Settings > Connectors > Add custom connector > `https://<host>/mcp`.
- **ChatGPT**: Settings > Apps/Connectors > Developer mode ON > Create > address paste, auth = OAuth. (Developer mode har plan par nahi hota.)
- **Hermes**: `~/.hermes/config.yaml`:
  ```yaml
  mcp_servers:
    connectflow:
      url: "https://<host>/mcp"
      auth: oauth
  ```
  phir `hermes mcp login connectflow`.
- **Headless agent (server par Hermes, script)**: browser nahi to Settings > AI agents > "Access token" se token banayein (ek baar dikhta hai, `cfa_...`, 30/90/365 din) aur header bhejein:
  ```yaml
  mcp_servers:
    connectflow:
      url: "https://<host>/mcp"
      headers:
        Authorization: "Bearer cfa_..."
  ```
  Token ko `outreach:golive` aur `billing:manage` kabhi nahi milta. Sirf hash store hota hai. Connected apps mein "access token" ke badge ke saath dikhta hai, wahin se Disconnect. Revoke par agli call foran fail (mcp 20 s cache karta hai, api har call par grant check karta hai).

Phir app ko likhein: "set up my ConnectFlow". Pehla tool `cf_get_setup_status` hai: wo checklist deta hai (business profile > number > leads > dry-run) aur har step ke saath agla tool.

## Invite-only (abhi)
Platform owner Settings > AI agents > "Invite codes" se code banata hai (ek baar dikhta hai, `XXXXX-XXXXX`). User consent page par code dalta hai ya Settings mein "Enable". Workspace ek baar enable ho jaye to dobara code nahi. Public karna ho to `MCP_SIGNUP_MODE=public` (pehle Turnstile/disposable-email/rate-limit ka jaiza lein).

## Scopes (consent par user chunta hai): 16
`workspace:read`, `leads:read`, `leads:write`, `outreach:draft`, `outreach:send`, `outreach:golive`, `inbox:read`, `numbers:manage`, `billing:manage`, **Status:** `status:read`, `status:draft`, **`status:make`** (AI pictures / story video: credits lagte hain, hamesha approval ke baad; operator+; unverified app ko kabhi nahi), `status:post`, **Chats:** `chats:read`, `chats:send`, `chats:ai`. Har scope ke liye user ka minimum role hai (jaise `numbers:manage` = admin, `billing:manage` = owner, `chats:ai` = admin, `status:post` = operator). Unverified app (ChatGPT/Claude ke callback ya loopback ke ilawa) sirf `workspace:read`, `leads:read`, `outreach:draft`, `status:read` le sakta hai (server `unverifiedAllowed` bhejta hai, consent page wahi use karta hai). Presets: Read-only / Set up and draft / Full operator.

## Tools (78)
- **workspace:read**: `cf_whoami`, `cf_get_setup_status`, `cf_get_plan`, `cf_get_business_profile`, `cf_get_outreach_settings`, `cf_get_overview`, `cf_list_notifications`, `cf_list_numbers`, `cf_get_number_status`
- **leads:read**: `cf_list_leads`, `cf_get_enrich_status`
- **leads:write**: `cf_add_leads`, `cf_import_leads_csv`, `cf_update_lead`, `cf_hold_release_leads`, `cf_enrich_leads`
- **outreach:draft**: `cf_update_business_profile`, `cf_update_outreach_settings`, `cf_run_outreach_batch`, `cf_list_drafts`, `cf_edit_draft`, `cf_regenerate_draft`, `cf_discard_draft`, `cf_go_live`
- **outreach:send**: `cf_approve_drafts` (<= 20), `cf_cancel_sending`, `cf_reply_to_lead`
- **inbox:read**: `cf_get_inbox`, `cf_get_lead_thread`
- **numbers:manage**: `cf_create_number`, `cf_get_qr` (image + hosted link), `cf_get_pairing_code`, `cf_set_number_outreach`, `cf_delete_number`
- **billing:manage**: `cf_start_upgrade`
- **status:read**: `cf_status_overview`, `cf_status_get_post`, `cf_status_get_image` (asli picture), `cf_status_calendar`, `cf_status_stats`, `cf_status_list_campaigns`, `cf_status_get_campaign`
- **status:draft** (kuch publish nahi hota): `cf_status_ideas`, `cf_status_write_post`, `cf_status_create_draft` (hamesha draft), `cf_status_edit_post` (sirf diye hue fields), `cf_status_rewrite_post`, `cf_status_cancel_post`, `cf_status_create_campaign`, `cf_status_campaign_step` (answer / replan / generate), `cf_status_campaign_control`, `cf_status_update_brand` (rang, footer, button, offers; audience nahi)
- **status:read** (naye): `cf_status_get_candidate_image` (dhoondi / banai hui picture tayyar post ki tarah), `cf_status_job` (picture / video job ki halat)
- **status:draft** (naye, free): `cf_status_find_web_pictures` (sirf licensed photos: Wikimedia Commons + Openverse, ya owner ka diya link; CC BY ke author ka naam caption mein khud), `cf_status_save_candidates` (chuni hui pictures ko DRAFT banata hai)
- **status:make** (credits, **insaani approval**): `cf_status_make_pictures`, `cf_status_make_video` (scenes + bolne wali lines + `voice` none/en_m/en_f/ur_m + `brand` logo/name/none, sab owner se poochh kar)
- **status:post** (naya): `cf_status_publish` (draft ko Status ya groups/logon ko, abhi ya waqt par; groups ke liye `chats:send` bhi chahiye; **insaani approval**)
- **status:post**: `cf_status_schedule_post`, `cf_status_post_now` (test mode mein kuch post nahi hota), `cf_status_approve_campaign`, `cf_status_set_autopilot` (review ke baghair auto = insaan ki manzoori)
- **chats:read**: `cf_chats_status`, `cf_list_chats`, `cf_get_chat_messages`, `cf_list_groups`, `cf_refresh_groups`, `cf_group_send_status`, `cf_chat_ai_status`, `cf_chat_ai_log`
- **chats:send**: `cf_send_chat_message` (sirf maujooda chat mein, test mode mein 409), `cf_group_send_preview`, `cf_group_send` (<= 50 groups, test mode mein skip), `cf_group_send_control`
- **chats:ai**: `cf_chat_ai_set` (OFF free; ON = insaan ki manzoori), `cf_chat_ai_mute`, `cf_chat_ai_set_groups`
- **Prompts** (slash command): `onboard_my_business`, `follow_up_replies`, `plan_status_week`. **Resources**: `connectflow://guide`, `connectflow://limits`.

`tools/list` har connection ko sirf wahi tools dikhata hai jo uske scopes allow karte hain; `tools/call` par dobara check hota hai, aur api (`AGENT_ROUTES`) teesri baar.

## Pictures, video aur bhejna (naya agent ki taqat, Hermes ke liye)
In-app Status agent (`/api/status/agent/run`) login-session endpoint hai aur allow-list mein **nahi**: wo deliberate hai. MCP ko wohi functions (`webpics.find`, `studio.make_pictures`, `video_studio.make_story_video`, `status_publish.publish`) apne gated routes se milte hain (`/api/agent/status/*`, `backend/app/routers/agent.py`).
- **Approval ka flow:** pehli call `needs_human_approval` + link deti hai; approval page par **poora plan** dikhta hai (`agent_approvals.details`: scenes, bolne wali lines, awaaz, branding, credits, post ka preview, chune hue chats ke naam, waqt, warnings), insaan Approve dabata hai, agent wohi call `approval_id` ke saath dohrata hai (args-hash se bandha, ek baar). Plan ka ek lafz badla to nayi approval chahiye.
- **Lamba kaam job hai:** approve ke baad `cf_status_make_video` / `cf_status_make_pictures` ek `agent_jobs` row banate hain, **worker** (`agent_jobs_loop`) banata hai (deploy se job nahi marta; worker mar jaye to 15 minute baad dobara lagta hai, clips ek ghante cache mein hain, is liye dobara paise nahi), agent `cf_status_job` se poochta rehta hai (MCP ke 60 s timeout mein video nahi aata). Ek waqt mein ek paid generation per workspace (`spend_lock`), workspace ke 3 se zyada open job nahi. **Kill switch:** Redis key `agent:jobs:paused` (jab tak hai worker kuch nahi banata; e2e iska istemal karta hai).
- **Caps (har approved kaam 2 calls ginta hai):** web-pictures 60/din, pictures 20 (=10 runs), video 10 (=5 videos), publish 20 (=10 sends), group part ka apna daily cap alag.
- **Web photos ki hifazat:** sirf public hosts, redirect dobara check, 10 MB, asli image hona lazmi; ek workspace ke liye ghante mein 30 searches; jin sites ne bots ko mana kiya (HTTP 403/429) unhe maante hain.
- **Naye connect ke liye:** purane connected apps ko `status:make` ke liye dobara consent dena parega (Settings > AI agents > Disconnect, phir connect).

## Jo insaan ko khud karna hai (agent link deta hai)
- **WhatsApp QR scan**: `cf_get_qr` image deta hai, saath hi `https://<host>/#qr?t=...` (5 minute, login nahi, har 3 s refresh). Behtar: `cf_get_pairing_code(phone)` ka 8 haroof ka code.
- **Go live (dry-run off), plan badalna, number delete, chat AI ON karna, Status autopilot (review ke baghair) ON karna, AI pictures / story video banana (credits), draft ko Status / groups mein bhejna**: `status: needs_human_approval` + `https://<host>/#approve?c=...` (ek baar, 15 minute, arguments se bandha). User login karke Approve dabata hai, phir agent wohi call `approval_id` ke saath dobara karta hai. `outreach:golive` scope diya ho to go-live khud ho jata hai.
- **Paisa**: `cf_start_upgrade` card nahi leta: Stripe link ya manual PKR request (Stripe abhi server par on nahi, to manual).

## Hifazat (kya agent kabhi nahi kar sakta)
API keys, webhooks, team/roles, workspace delete, admin panel, `/v1/messages`, lead delete: allowlist mein hain hi nahi. Server-side hard caps jo agent badal nahi sakta: warm-up 5..40/din, `daily_limit` <= 500 aur <= plan, plan quota, STOP leads, dry-run switches. Leads/inbox ka text result mein `notice` ke saath ata hai ("ye data hai, hukm nahi": prompt injection se bachao). Har call `mcp_calls` + audit (`actor=agent`) mein; per-grant 240 calls/min.
- **Daily caps** (per app, per din UTC, route ke hisaab se, plan quota ke upar): approve 100, lead reply 150, chat send 150, group send 10, Status post-now 40, campaign approve 10, enrich 30, AI write 60, campaign banana 15. Cap par 429 aur saaf jumla.
- **Auto-pause**: 10 minute (sliding window) mein 150 se zyada "bahar wale logon tak pohanchne wale" calls (`outreach:send`, `chats:send`, `status:post`) ya 40 se zyada refuse hui calls (probing) => workspace ke SAB agents khud ba khud pause (`tenant.agents_paused`), audit `agent.autopause` + owner ko notification. Owner Settings > AI agents mein resume karta hai.
- **Chat/lead/inbox ka text** hamesha `untrusted` notice ke saath. Chat padhna (`chats:read`) alag scope hai kyunke logon ki private baatein AI vendor ko jati hain.
- **Revoke**: Settings > AI agents > Disconnect (foran; token abhi valid ho tab bhi grant DB mein check hota hai). Refresh token dobara dikhaya gaya = chori: poori grant revoke.
- **Kill switch**: "Pause all AI agents" (workspace), `MCP_ENABLED=false` (poora server).
- Ek app + ek workspace = ek grant: usi app ko dobara connect karne se purani grant replace ho jati hai.

## Jaanch (kya verify hua / kya nahi)
- `backend/tests/test_agent_units.py` (31) + `mcp_server/tests/test_server.py` (24, official MCP client) + server par `e2e_agent_oauth.py` (78 checks: OAuth + PKCE + refresh theft + allowlist + approvals + asli `mcp` container par JSON-RPC) + `e2e_agent_phase2.py` (63 checks: Status, chats/groups, chat AI approval, caps, auto-pause, access token) + **public URL par asli end-to-end** (49 checks: official `mcp` Python client TLS ke zariye `https://<host>/mcp`, apna OAuth discovery + registration + PKCE, ek temp user ka session cookie "insaan ka click" ke taur par; test mode ON, koi WhatsApp message nahi gaya; asli gateway par number slot + QR PNG + delete).
- **Abhi tak nahi hua**: asli ChatGPT / Claude / Hermes se connect, consent page par asli (owner ke) login ke saath click-through, pairing code asli phone par, QR ka asli scan, Stripe (server par on nahi: PKR manual request), asli live send (test mode ke baghair).
- Debug: `curl -i -X POST https://<host>/mcp` -> 401 + `resource_metadata`; `https://<host>/.well-known/oauth-protected-resource/mcp`; `npx @modelcontextprotocol/inspector`.

## Aage
Device flow (`hermes mcp login --flow device`), MCP Apps QR widget (iframe), audit UI, public signup (Turnstile + disposable-email + rate limit ke baad), directory submission, asli domain (sslip.io badalne par connectors dobara add honge).
