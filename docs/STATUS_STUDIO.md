# Status Studio: "Write it all with AI" (plan pehle, banana baad mein)

Status > Create > **✦ Write it all with AI**. Agar post ki picture **AI picture ya AI video** hai (Picture menu mein *AI picture* / *AI video*, ya *Automatic* aur AI Creativity on), to AI foran credits kharch nahi karta. Pehle ek **plan** dikhata hai; aap manzoor karte hain; tab banata hai. (Free designed card ka purana seedha raasta ussi tarah hai: foran likh deta hai.)

## Owner ke liye (UI)
1. Button dabayein. AI aap ka business data parhta hai: **knowledge base (RAG context)**, current offers, haal ke posts, brand ki zubaan. Ye sirf text-AI ka ek call hai, **credits nahi lagte**.
2. **Plan** dikhta hai:
   - **The idea**: naya headline / second line / caption / offer badge + "Why" (ye idea is business ke liye kyun theek hai).
   - **Pictures**: 2-3 **alag alag tarah ke** picture prompts (jaise close-up, wide scene, still life). AI batata hai ke kitni banana theek rahengi (recommended); aap tick se chunte hain **kitni chahiye** (max 3, credits aur limits ke andar). Har prompt khud edit kar sakte hain.
   - **Video**: **kahani** (2-4 jumle aap ki zubaan mein), **lambai** (slider 3-15 s; AI ka suggestion likha hota hai) aur kharch ka andaza. Kahani badlein to **Update plan** dabana parta hai (AI video ki English instruction dobara likhta hai); tab tak "make" band rehta hai.
   - **Want something different?**: ek line likhein ("weekend offer par banao", "log khana khate dikhao", "chhoti video") aur **Update plan**: AI plan ko ussi hisaab se badal deta hai. Jitni dafa chahein.
3. Neeche likha hota hai: "2 pictures, about 180 credits, 1820 left this month" aur hara button **"Looks good: make 2 pictures"**. Ye **ek hi aakhri sawal** hai: isi button se pehle kuch nahi banta.
4. **Pictures**: banne ke baad thumbnails; jo rakhni hain tick karein (har ek apna draft banti hai, wohi words ke saath); baqi 2 ghante baad khud mit jati hain. "Change the plan and make again" se naye prompts ke saath dobara. **Video**: seedha draft ban kar composer mein khulti hai (1-4 minute lagte hain; window khuli rakhein).
5. Hamesha **draft** banta hai. Post/Schedule aap khud dabate hain.

## Hifazat
- **Video preview:** `.st-prev video` ka CSS pehle nahi tha, is liye 720x1280 video card mein kat kar dikhti thi; ab `object-fit:contain` ke saath poori 9:16 dikhti hai (2026-12-04).
- Credits: AI Creativity ka wahi hisaab (mahine ke credits = workspace ki setting aur plan ka kam, roz/mahine ki picture limit, plan mein video ka switch). Zyada manga to server "You can make N picture(s) now" kehkar mana karta hai, kuch kharch nahi hota.
- Koi picture na bani to "No credits were used"; kuch bani kuch nahi to baqi aati hain aur note batata hai.
- GlobalGPT ki Idempotency-Key: ek hi request ka retry dobara paise nahi leta; "make again" naya `round` bhejta hai, is liye nayi picture banti hai.
- Candidates sirf Redis mein (2 ghante), storage mein nahi: jo chuni nahi gayi wo khud ghayab, koi kachra nahi.
- Role: operator ya upar. MCP agent in routes tak nahi pohanch sakta (deny-by-default).

## Technical
| Cheez | Jagah |
|---|---|
| Plan likhne wala AI (`status_plan`, `normalize_plan`, ek hi shakal hamesha) | `backend/app/ai.py` |
| Plan / pictures / use / video ka logic, limits | `backend/app/status_studio.py` |
| API `POST /api/status/studio/plan` (+`plan`,`feedback` = badlav), `/studio/pictures`, `/studio/use`, `/studio/video` | `backend/app/routers/status.py` |
| Video ka seedha kaam (`video_post`, `video_credits_for`: GlobalGPT ka asli rate-card, 3 s=500, 5 s=700, 8 s=1200, 10 s=1400, 15 s=2100; ~140 credits/second) | `backend/app/status_creativity.py` |
| UI | `frontend/src/components/status/Studio.tsx` (+ `Composer.tsx` mein button), styles `.stu-*` in `status.css` |
| Tests | `backend/tests/test_status_studio_units.py`, `test_ai_fallback_units.py` |

# Text-AI ka backup provider (balance khatam hone par)
**2026-12-04 ki wajah:** DeepSeek ka account balance 0 ho gaya (`GET /user/balance` -> `is_available:false`, HTTP 402), is liye har AI call par "The AI service is not available right now (the platform's AI balance is used up)" aata tha. Ye code ka bug nahi, balance ka masla hai: **platform.deepseek.com par top-up** asal ilaaj hai.

**Ab provider ki zanjeer hai (`backend/app/ai.py`, `_providers`): DeepSeek -> SenseNova (`SENSENOVA_API_KEY`, **international** gateway `https://token.sensenova.ai/v1`, model `sensenova-6.8-flash` (~10 s ek plan); `SENSONOVA_API_KEY` ka ghalat spelling bhi chalta hai) -> GlobalGPT fallback.** Jis provider ka account reject ho (401/402/403) use 10 minute ke liye chhod diya jata hai, phir dobara try hota hai (top-up khud pakad leta hai). **Sabaq (2026-12-04):** pehle SenseNova ki keys `token.sensenova.cn` par 401 Forbidden deti rahin kyunke keys **platform.sensenova.ai (international)** ki thin: key aur gateway ka region milna zaroori hai. `.ai` gateway par teeno keys theek chal gayin. Purani tafseel: ek **backup** hai: `AI_FALLBACK_MODEL` set ho to main provider ke 401/402/403 par wohi call backup par jati hai (10 minute tak seedha backup, phir main dobara try). Base URL aur key khali ho to GlobalGPT ki (`GLBGPT_API_KEY`, OpenAI-style chat). Server `.env` mein `AI_FALLBACK_MODEL=deepseek-v4.1-flash` lagi hai (GlobalGPT par test: 1.8 s, JSON mode theek). Backup ka kharch GlobalGPT ke credits se hota hai. Band karna ho to wo line hata kar `docker compose up -d --force-recreate api worker`. Do alag provider chahiye to `AI_FALLBACK_BASE_URL` / `AI_FALLBACK_API_KEY` bhi diye ja sakte hain. Admin ko `ai_key` event har ghante ek dafa milta rehta hai jab tak main account theek na ho.
