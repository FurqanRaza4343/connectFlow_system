# WhatsApp Status (stories): structure aur technical tareeqa

Ye document puraane (legacy) dashboard `http://127.0.0.1:3100` ke **WhatsApp Status** tab ke liye hai. Code `legacy/orchestrator/` mein hai (ye folder git mein nahi, `.gitignore` mein hai). Naye SaaS par port baad mein hoga, uska plan alag hai.

## 1. Ye kya karta hai

Aap ke business ka data (`legacy/data/company_knowledge.md`) aur aap ke "Current offers" parh kar **DeepSeek text likhta hai**, hamara renderer **picture banata hai**, aur **OpenWA** usay aap ke WhatsApp number se **Status (24 ghante ki story)** laga deta hai: abhi, kisi waqt par, ya poore campaign ke taur par (jaise 14 din, har 12 ghante).

Teen tareeqe: **Create** (ek post, apne haath se ya AI ki madad se), **Planner** (poora campaign: AI plan banaye, likhe, aap approve karein), **Autopilot** (roz tay waqt par khud draft ya post).

## 2. Sab se ahm baat: kaun sa kaam kaun karta hai

| Kaam | Kaun | Kaise |
|---|---|---|
| Idea, headline, caption, roadmap likhna | **DeepSeek** (`deepseek-v4-pro`, ya `STATUS_MODEL`) | `src/ai.mjs`: `statusIdeas`, `planCampaign`, `writeCampaignItems` |
| Picture (card) banana | **Hamara code** | `src/render.mjs`: SVG text -> `@resvg/resvg-js` -> PNG 1080x1920 |
| AI background picture (optional) | **Image API** (Together FLUX ya OpenAI) | `src/imageapi.mjs`, sirf background, text nahi |
| WhatsApp par post karna | **OpenWA** | `POST /api/sessions/:id/status/send-image` (ya `send-text`), `DELETE .../status/:id` |
| Waqt par post karna, retry, safety | **Orchestrator** | `src/status.mjs` `statusTick()` har 60 second |

**DeepSeek image nahi bana sakta** (uska output sirf text hai). Isi liye text aur picture alag hain. Text hamesha hum khud likhte hain: AI image models spelling bigaad dete hain ("30% OFF" ko "3O% OFFF").

## 3. Architecture

```
Browser (Status tab: stories.js, planner.js)
   |  /api/stories/*   /api/campaigns/*
   v
dashboard/server.mjs  ----------------------------------------------+
   |                                                                |
   |-- status.mjs   (posts, render, post-now, autopilot, caps)      |
   |      |-- render.mjs     SVG -> PNG (resvg, fonts in container) |
   |      |-- imageapi.mjs   AI background (optional)               |
   |      |-- ai.mjs         DeepSeek (ideas / plan / write)        |
   |      `-- whatsapp/index.mjs -> openwa.mjs -> OpenWA (Status)   |
   |-- campaigns.mjs (slots, plan, write, approve, calendar, stats) |
   `-- db.mjs  SQLite: status_posts, status_campaigns, status_usage |
                                                                    |
scheduler.mjs  every 60 s: statusTick() then campaignTick() <-------+
```

Node `node:sqlite`, koi framework nahi. Wahi ek npm package: `@resvg/resvg-js` (picture banane ke liye; WhatsApp SVG nahi leta aur Node mein image banane ka apna tool nahi).

## 4. Files

- `src/status.mjs`: engine (create/update/post/delete, caps, autopilot, `statusTick`).
- `src/campaigns.mjs`: slots ka hisaab, plan, write, approve/pause/resume/cancel, `calendar()`, `stats()`.
- `src/render.mjs`: 8 designs, rang aur readable text colour, Urdu (RTL), badge, button, footer.
- `src/imageapi.mjs`: provider adapter (`together` / `openai`).
- `src/ai.mjs`: DeepSeek client (`chat`) aur Status ke 3 functions.
- `src/dashboard/server.mjs`: routes. `public/stories.js` (Create, Brand kit, Posts), `public/planner.js` (Planner, calendar, charts).
- `src/selftest-status.mjs`: 88 checks (nakli OpenWA/AI/image servers, asli DB nahi chhoota).

## 5. Data model (SQLite)

**`status_posts`**: ek row = ek Status. Ahm columns: `state`, `headline/sub/badge/cta/caption/link`, `btn_link` (`''`, `'wa'` ya `https://...`), `template`, `accent/dark/ink`, `overlay/pos/plain` (apni picture ke liye), `bg_file` (background ya upload), `image_file` (final PNG), `scheduled_at`, `posted_at`, `expires_at`, `owa_status_id`, `campaign_id/plan_theme/plan_day`, `auto`, `tries`, `error`.

State machine: `draft -> scheduled -> posting -> posted`, ya `failed`, `cancelled`.
- `posting` post bhejne se **pehle** likha jata hai. Agar process beech mein mar jaye ya jawab ka pata na chale, row `failed` ho jati hai aur **khud dobara nahi bheji jati** (do baar story lagne se behtar hai ke aap check karein).

**`status_campaigns`**: brief, days, frequency (`interval_hours` ya `per_day`), window, `start_date`, `state`, `plan_json` (har slot: n, day, time, at, theme, angle), `questions_json`, `summary`, `total/generated`, `busy_since`.
Campaign states: `planning -> asking|planned -> generating -> review -> running -> done`, aur `paused`, `cancelled`, `failed`.

**`status_usage`**: roz ke hisaab se AI ideas, AI pictures, posted, andaazi kharcha.

## 6. Ek post ka safar (Create)

1. Aap fields bharte hain (ya AI ke 3 ideas mein se ek chunte hain). **Preview** `POST /api/stories/preview` se PNG data-URL mangta hai (kuch save nahi hota).
2. **Post now / Schedule / Save draft** -> `createPost()`: row banti hai, background (card, apni upload, ya AI) tay hota hai, PNG `state/status-media/s<id>.png` mein banta hai.
3. Post ke waqt `postNow()`: Dry-run? -> sirf simulate. Session `ready`? -> warna error ya 15 minute baad dobara. Row ko `posting` karo -> OpenWA `send-image` (base64 + caption) -> `posted`, `expires_at` = 24 ghante.
4. **Caption** = aap ka text + contact line + `👉 button text: link`. 1024 se barhe to **link bachta hai, text kat'ta hai**.

**Har field optional hai** (headline, second line, badge, button text, link, caption, contact line, picture). Sirf **bilkul khali** Status refuse hota hai ("Add a picture or some text first"); rule `status_engine.settle()` mein hai aur create, edit aur preview teeno par lagta hai:
- Sirf picture (koi lafz nahi) -> picture jaisi hai waisi hi jati hai (`card_options`: lafz na hon to `plain`, brand footer bhi nahi chhapta).
- Sirf headline / second line / badge / button text -> designed card jis par jo likha wohi.
- Picture nahi aur card ke lafz nahi, sirf caption ya contact line -> **WhatsApp text Status** (`kind = text`, rang wala background); preview mein wohi lafz ek rang wale card par dikhte hain.
- Baad mein headline ya picture jod den to wohi post khud designed card / picture Status ban jati hai (har save par dobara tay hota hai).

## 7. Link aur "button"

Status ki picture par **koi tappable button nahi ho sakta**. Card par button sirf design hai ("Tap the link below ↓"). Asli tappable cheez **caption ka link** hai. "Chat on WhatsApp" = `https://wa.me/<number>?text=...`; number Brand kit se, khali ho to connected session ka number. Sirf `https://` ya `wa` qubool; `javascript:`, `ftp:` wagera refuse.

## 8. Campaign Planner

1. **Slots** (code hisaab lagata hai): `dayTimes()` + `computeSlots()`. "Har 6 ghante" ka matlab window ke andar (jaise 09:00-22:00 -> 09, 15, 21). Roz zyada se zyada 5, poore campaign mein 150 tak, 45 din tak.
2. **Plan** (`planCampaign`, DeepSeek): brief + company data + offers + pichhle 14 din ke headlines. Wapas: ya to **sawal** (zyada se zyada 3, sirf jab bina jawab ke plan na ban sake) ya **roadmap** (har slot ka theme + angle). Mix: tips+service ~40-50%, trust 20%, offer sirf agar maujood, greeting ~10%, aakhri post cta. Code ke checks: theme galat ho to `tip`; offer nahi hai to `offer` -> `service`.
3. **Plan background mein chalta hai** (reasoning model 1-3 minute leta hai): page animated words aur timer dikhata hai, aap page chhor sakte hain. Server restart ho to campaign `failed` ho kar "Plan again" ka button deta hai.
4. **Write** (`writeCampaignItems`): 5-5 posts ki batches. Har post render hokar `draft` banti hai, `scheduled_at` mein uska tay waqt. Dobara chalayein to jo ban chuki unhein dohrata nahi.
5. **Review -> Approve all**: sab drafts `scheduled` ho jate hain (guzre hue waqt wale cancel). Phir `statusTick` unhein waqt par post karta hai. Approve se pehle **kuch post nahi hota**.
6. Pause (scheduled -> draft), Resume, Cancel; sab post ho jayein to campaign `done` aur notification.
7. **Apni pictures + free designed cards (2026-11-25, migration 0021):** campaign form mein "Your own pictures" (60 tak, har ek par optional note "isme kya hai"). Browser pehle picture ko 1920 px JPEG banata hai, `/api/status/upload` se chadhata hai (per workspace 150/ghanta). Server `clean_photos` har key ko Redis marker se check karta hai (sirf isi workspace ki abhi upload ki hui picture), sab ko campaign ke `photos` mein likhta hai. **Slots se zyada pictures = 422** (aur form mein dikhta hai). Pictures poore schedule mein **barabar faslay se** baant di jati hain (`spread(n, k)`: 5 pictures / 28 posts = post 3, 9, 15, 20, 26), baqi posts **free designed cards** (`fill_cards`, default ON). Checkbox band karne par sirf picture wale slots bachte hain (`thin_slots`: slots ghat kar picture ke barabar, poori muddat mein phaile). Slot ke `pi` field = picture ka number. AI planner/writer ko slot mein `picture: <note>` milta hai (AI picture dekh nahi sakta, sirf aap ka note): note na ho to caption "general" rakhta hai. Picture post: `photo_text` band (default) = picture jaisi hai waisi (poori, kati hui nahi: 9:16 ke andar `meet`, peeche usi ki blurred copy), text caption mein; ON = picture par headline chhapti hai. Picture ka file `status_campaigns.photos` mein tab tak "known" hai jab tak campaign cancelled/done na ho (orphan sweeper `assets_sweep.known_keys` use na mita de); campaign hatane par wo files bhi hat jati hain jin ko koi post use nahi karta. "Every 12 hours" ka matlab ab form mein sach mein 2 post/din (`fitWindow`: 10:00 aur 22:00; 8 ghante = 07/15/23; 6 ghante = 05/11/17/23); form saaf likhta hai "28 posts (2 a day, at 10:00 and 22:00 for 14 days)".

8b. **Picture ka size / zoom / position (2026-11-27, migration 0022):** story hamesha **1080 x 1920 px (9:16)** hai. Composer mein apni picture ke neeche "Picture size and position": *Whole picture* (poori picture, peeche usi ki blurred copy) ya *Fill the screen* (poori screen bharti hai, kinare kat te hain), Zoom 30-300 % (- / + aur slider), Move left/right aur up/down (-100..100 %), Reset. Har tabdeeli ke 0.5 s baad preview khud dobara banta hai. Server: `status_render.frame_of/photo_layer` (zoom beech se, phir move: ek SVG transform), post par `fit/zoom/px/py` save (`status_posts`), `clean_fields` mein clamp (zoom 30-400, move +-100). Default: "picture only" = whole, text wali picture = fill (purane posts ka haal wahi). Edit karte waqt preview post ki apni picture use karta hai (`/preview` ka `post_id`). Browser phone ki badi photo (25 MB tak) pehle 1920 px JPEG banata hai. Chhoti picture (< 720 px chaudi) par "stretched xN, thodi dhundli" ki warning aur campaign grid mein "small" nishan.
8c. **Calendar mein din par "+" (2026-11-27):** Planner calendar mein aaj aur aage ke har din ke khane mein "+" : dabane par Create tab khulta hai, us din ka 10:00 pehle se bhara hua ("Schedule" dabayein). Ek din mein plan ki hadd (growth 5) tak posts.
8d. **Dry-run aur schedule (2026-11-27):** dry-run ON ho to waqt par aane wali post **post nahi hoti**: wo draft ban jati hai, **apna waqt kheeche rakhti hai** (calendar mein uske din par dikhti hai) aur likhti hai "Turn dry-run off, then press Post now". Pehle ye waqt mita deti thi aur calendar se gayab ho jati thi. Dry-run band karne ke baad guzri hui post khud late nahi bheji jati: calendar mein khol kar *Post now* ya naya waqt.

8e. **Picture dhundli kyun (2026-11-27):** text wali picture pehle hamesha "Fill the screen" thi: 324 x 216 ki chaudi picture ko 9:16 screen bharne ke liye **8.9 guna** bada karna parta tha (sirf beech ki ek patli patti dikhti aur poori dhundli). Ab `status_render.auto_fit(w, h)`: fill tabhi jab picture ka bara hissa bachta hai (lambi phone photo); chaudi/square/chhoti picture **poori** dikhti hai (3.3 guna, peeche blur). Server picture ka size header se parh leta hai (`status_engine._bg_load`). Owner "Fill the screen" khud chun sakta hai. Chhoti picture (< 720 px chaudi) par preview ke neeche warning. Asli hal: kam az kam 1080 px chaudi picture.
8f. **Status ki audience: apne WhatsApp contacts (2026-11-27, migration 0023 `status_profiles.use_contacts`):** pehle audience sirf "contacted leads + hath se likhe numbers" thi, is liye "No audience yet" aata tha. Ab Brand kit & Autopilot mein switch **"Also show my Status to my WhatsApp contacts"** (aur khali audience wale banner mein ek click ka button). Gateway se number ka address book (`list_contacts`, sirf `isMyContact`, blocked aur apna number nahi), Redis mein 6 ghante (`status:contacts:<instance>`), sab se pehle wo jin se haal mein chat hui (naam se mel), phir naam ke hisab se, **256 tak** (hamari hadd `MAX_AUDIENCE`). `@lid` chats (privacy ID) audience mein nahi jate: unka phone number nahi hota. `POST /api/status/contacts/refresh` (operator+). Dry-run ke dauran koi post nahi jati.
8g. **AI Creativity: GlobalGPT se picture aur video (2026-11-30, migration 0024, `app/glbgpt.py` + `app/status_creativity.py`):** Brand kit mein naya card "AI Creativity". On karein to Status ki pictures (Create tab, autopilot, campaign) GlobalGPT (`api.glbgpt.com/v1`, key `sk-glb-...` server ki `infra/.env` mein `GLBGPT_API_KEY`) se banti hain; headline hamara renderer upar likhta hai, is liye lafz hamesha saaf aur sahi zaban mein. GlobalGPT ka kaam asynchronous "task" hai (`POST /v1/tasks`, phir `GET /v1/tasks/{id}` jab tak `succeeded`, nateeja `output.url`, 30 din rehta hai); har task par `Idempotency-Key` hai, is liye dobara try par credits do baar nahi katte. Hisaab **credits** mein hai. **Asli qeematen (GlobalGPT ke apne `POST /v1/tasks/estimate` se, 2026-11-30):** default model `gpt-image-2.6` 9:16 picture = **87 credits** (bahut achi quality, live test mein dekhi); `gpt-image-2.5` 320; `flux-3-image-klein` 24, `flux-2-pro` 100, `nano-banana` 100; video `kling-v3` 720p 5 s = **700** (3 s = 500). Planning ke liye constants `GLBGPT_IMAGE_CREDITS=90`, `GLBGPT_VIDEO_CREDITS=700` hain, lekin har task ke asli credits (`credits_reserved`) usage mein likhe jate hain. 52,000 credits mahine mein ~590 pictures (ya videos ke saath kam); workspace ka mahine ka budget `creativity_credits` hai aur plan ki had se zyada nahi ho sakta (trial 1500, starter 6000, growth 20000; videos sirf growth). **AI khud faisla karta hai** (`status_creativity.plan_visuals`): campaign mein pehle thode videos (kam: 6 posts mein ek, zyada se zyada 4, kyunke ek video ~7 pictures ke barabar), phir jitni pictures credits aur mahine ki limit ke andar aayein, poore schedule mein phaila kar; baqi posts free designed cards. Kuch khatam ho (daily limit, monthly limit, credits, GlobalGPT ki ghalti) to post **card ban jati hai, error nahi**, aur post par wajah likhi hoti hai. Video post (`kind=video`, mp4 `image_key` mein) sirf lafz badalne deti hai, video wahi rehta hai; WhatsApp par `POST /sessions/:id/status/send-video` se jata hai. **Dhyan:** GlobalGPT ka "Unlimited" plan 52,000 credits mahina hai (advanced models credits kharch karte hain), aur unke Help Center mein likha hai ke API abhi supported nahi, jabke docs/changelog (17 Sep 2026) kehte hain ke API live hai: asli test key ke saath hi hota hai (`scripts/glb_smoke.py`).

8h. **"Write it all with AI": sirf EK post, campaign nahi (2026-11-30, `POST /api/status/write`, `status_engine.write_post`):** Create tab ke "From my business data" aur "My prompt" dono panels mein button **✦ Write it all with AI**. Planner ke calendar mein kisi din par "+" dabayein to wo din (`presetWhen`) pehle se bhara hota hai. Ek click par AI company data, offers aur (agar likha ho) prompt se headline, sub-line, caption, button aur picture ka scene khud likhta hai, design chunta hai, picture AI Creativity (GlobalGPT) se banwata hai aur nateeja **draft** ban kar editor mein khul jata hai, us din ke samay ke saath (calendar mein dikhta hai). **Kuch post nahi hota**: owner dekh kar Schedule ya Post now dabata hai. Picture ka intikhab: Automatic (Brand kit ka AI Creativity switch), Designed card (free), AI picture, AI video (Growth plan, Brand kit mein videos on). Credits/limits khatam hon to free card ban jata hai aur wajah post par likhi hoti hai; video na ban sake to picture banti hai. Guzra hua din ho to draft bina samay ke; 45 din se aage 422. Editor mein AI picture wali post ab "AI picture" dikhati hai (pehle "Designed card" dikhta tha), preview mein bhi wohi picture aati hai, **↻ Make a new AI picture** nayi banata hai (na ban sake to purani rehti hai), aur "Designed card" chunne se AI picture hat jati hai (`PUT /posts/{id}` ka `new_background`).

## 9. Autopilot

Settings: on/off, times (`11:00,19:00`), roz ki hadd (<=5), *review* (draft aap ka intezar kare) ya *auto* (10 minute tak jitter ke saath khud post). Har slot ka marker **pehle** likha jata hai (crash par do post nahi). Brand kit wahi istemal hota hai jo Create tab mein.

## 10. DeepSeek aur token

- `deepseek-v4-pro` **reasoning** model hai: uski sochne wali tokens bhi `max_tokens` mein ginti hain. Isi liye 14 posts ka plan 6000 se upar chala gaya aur "output cut off" aaya. Ab Status ke calls 12000 se shuru hote hain aur cut-off par **khud double** hokar dobara try karte hain (32000 tak). Balance ka masla nahi tha (balance $1.31 available tha).
- `STATUS_MODEL` (`.env`, optional): Status ke liye tez/sasta model, khali = `MODEL`. Isse planning jaldi hogi; quality ka farq khud parkh lein.
- AI ko sakht rules: sirf knowledge base, offers box aur aap ka brief; koi daam/discount/client **invent nahi**. Offer tabhi jab "Current offers" mein ho ya brief mein likha ho.

## 11. AI picture (optional) aur kharcha

`IMAGE_PROVIDER=together` (FLUX.1 schnell, ~$0.003/picture) ya `openai` (gpt-image-1-mini, `IMAGE_QUALITY=low|medium`, ~$0.006 / $0.015). Daam third-party blogs aur provider pages se hain: key lene se pehle provider ka page dekhein. Hadd: roz aur mahine ki (Brand kit & Autopilot tab). AI picture sirf **background** hai; headline/offer/footer hum upar likhte hain. `IMAGE_API_KEY` sirf `legacy/orchestrator/.env` mein, kabhi chat mein nahi.

## 12. Buttons ka matlab

| Button | Kya karta hai | WhatsApp par asar |
|---|---|---|
| **Post now** | abhi post | live ho jata hai |
| **Cancel** (draft/scheduled par) | post ko plan se nikalta hai (state `cancelled`) | kuch nahi, kyunke post hui hi nahi |
| **Delete from WhatsApp** | live Status ko WhatsApp se hata deta hai | **haan, sab ke liye gayab** |
| **Remove from list** | sirf is dashboard ki list se row aur uski picture files hatata hai | **koi asar nahi**: live Status 24 ghante rehta hai |
| **Edit & repost** | live Status ki **copy** composer mein kholta hai | naya Status lagta hai; purana tab hatta hai jab "Delete the old live Status" tick ho |

## 13. Post karne ke baad caption edit?

**Nahi.** WhatsApp posted Status ko edit karne nahi deta, aur OpenWA mein bhi edit ka endpoint nahi. Isliye hum **Edit & repost** dete hain: copy mein caption/text badal kar naya Status post, aur (tick ho to) purana delete. Nuksan: naye Status ke viewers zero se shuru hote hain.

## 14. Safety

Dry-run on ho to kuch post nahi hota. Session `ready` hona chahiye. Gateway ka 429 (pacing) sirf reschedule karta hai, 6 koshish ke baad `failed`. Mojooda row ko ek hi caller `posting` kar sakta hai. Roz 5 se zyada nahi. Uploads: sirf PNG/JPEG/WebP, 3 MB, magic-bytes check. Link validation. Offers ka sakht rule.

## 15. WhatsApp ki hadein (jo hum badal nahi sakte)

- Status sirf unhein dikhta hai jinhon ne aap ka number save kiya ho (aur jo aap ki privacy list mein hon).
- 24 ghante baad khud khatam. Caption 1024 characters tak.
- **Views nahi milte**: OpenWA ye data nahi deta. Assal nateeja naapne ke liye post mein keyword rakhein ("AI likh kar reply karein") aur aane wali chats ginein.
- OpenWA ka `/chats` page Status ko chhupata hai aur aap ka apna status store nahi karta. Apna status sirf phone mein *Status / Updates -> My status* mein dikhta hai.
- Naya gateway (Baileys) mein audience list (`statusRecipients`, 256 tak) zaroori hai; purana (whatsapp-web.js) aap ki privacy setting istemal karta hai.

## 16. Chalana aur test

- Deploy: `cd infra && docker compose --profile legacy up -d --build orchestrator` (static files image mein bake hoti hain, isliye har tabdeeli par rebuild).
- Test (image ke andar, asli DB/WhatsApp nahi chhoota): `docker run --rm --entrypoint node -e OG_STATE_DIR=/tmp/st <image> src/selftest-status.mjs`.
- Masail: *"DeepSeek output cut off"* (ab khud theek hota hai; phir bhi aaye to `STATUS_MODEL` ya brief chhota karein); *HTTP 400* ka matlab server ne wajah ke saath mana kiya, wajah page par likhi aati hai; website crawl ke DNS masle `docs/LEGACY.md` mein.
