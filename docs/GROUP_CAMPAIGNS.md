# Daily group campaigns (Chats & groups > Daily campaigns)

Ek number se **groups aur chune hue logon** ko roz (ya chune hue din) ek tay waqt par post bhejna: picture + caption, ya sirf text. Kai posts hon to din ba din badalte hain (din 1 = post 1, din 2 = post 2 ...).

## Owner ke liye (UI)
Menu: **Chats & groups** > tab **Daily campaigns**.

1. **+ New campaign**.
2. **Name**: sirf aap ko dikhta hai, History mein bhi isi naam se aata hai.
3. **Who gets it**: tab *Groups* (search, "Tick all shown", admin-only groups par "admins only" nishan) aur tab *People*: naam + number likhein (country code ke saath, jaise `+92 300 1234567`) ya "Or pick from your chats" se apni chat chunein. Groups + log milakar ek run mein number ka roz ka hadd (default 30) se zyada nahi ho sakte.
4. **What to send**: har post = ek picture (media library se ya naya upload) + caption, ya sirf text. Dayen taraf WhatsApp jaisa preview. **+ Add another post** se aur posts. Posts ko ↑ ↓ se tarteeb dein. Ek hi post ho to wohi roz jata hai. Kai posts par "Start again from post 1 after the last one" (repeat) ya band (aakhri post ke baad campaign "Finished").
5. **When**: waqt, din (Mon-Sun, ya Every day / Mon-Fri / Weekend), optional Start date aur **End date (last day to send)**: end date ke baad campaign khud "Finished" ho jata hai (note: "The end date was reached."). End date khali ho to campaign pause/delete karne tak chalta rehta hai; kai posts hon aur "Start again" band ho to aakhri post ke baad Finished. **Time zone har campaign ka apna hai** (editor mein select): naya campaign workspace ka timezone leta hai, lekin agar wo abhi default UTC hai to is computer (browser) ka timezone chunta hai. Select ke neeche likha hota hai 'abhi us zone mein kya baja hai', aur UTC chunne par warning aati hai. List mein agar campaign ka zone aap ki ghari se alag ho to warning batati hai ke agla send aap ki ghari par kab hai (jaise '13:00 UTC = 18:00 aap ki ghari'). Advanced: do chats ke darmiyan pause (default 45-120 s).
   **Also post this to my WhatsApp Status** (checkbox, "What to send" ke neeche): har run mein wahi post (picture + text) aap ke WhatsApp **Status** par bhi lagti hai, groups se pehle, foran. Status aap ke contacts ko dikhta hai (WhatsApp mein groups ka Status nahi hota). Text 900 haroof tak (ya picture ho to caption 900 tak); picture, picture-status banti hai. Status fail ho jaye (limit, 3 MB se bari picture, trial...) to groups phir bhi jate hain aur History mein "WhatsApp Status: ..." likha aata hai. Dry-run ON ho to Status bhi nahi lagta.
6. Dayen "Review" card live batata hai: agle 7 sends (kis waqt, kaun si post), warnings, aur roz ka budget.
7. **Start campaign**. Pehla run: agli baar jab ghari us waqt par pohnche.

**Edit / roz ka kaam** (campaign card par): *Pause* / *Resume* (pause ke dauran guzre hue din "poore" nahi kiye jate), *Send now* (agli post abhi bhej do; schedule nahi badalta), *Skip next* (agla run chhor do; post agle din ke liye rehti hai), *Edit* (naam, log, posts, waqt, din sab badal sakte hain; agla run naye waqt se nikalta hai), *Delete* (chal raha run roka jata hai; History rehti hai), *Details* (agle 10 sends + pichle runs + kis kis ko jata hai).

Groups tab mein groups tick kar ke **Make a daily campaign** bhi dabaya ja sakta hai.

## AI auto-reply campaign wale chats mein chup rehta hai
Jis group ya shakhs ko koi **unfinished campaign (Running ya Paused)** post bhejta hai, us chat mein chat-AI (Chats & groups > Settings > AI auto-reply) **kisi ko jawab nahi deta**, chahe AI "Groups" / "All" mode mein ho aur "every message" chuna ho (`chatai.decide(... campaign_chat=True)` -> `~campaign`, chup, log mein nahi). Post ke jawab aap ke liye rehte hain. Campaign Finished ya Delete ho jaye to AI wahan dobara jawab de sakta hai. AI "off" ho to pehle hi kuch nahi hota.

## Hifazat (sab purane group-send ke qaide ussi tarah lagu)
Har run ek aam `GroupSend` job banata hai, isliye: do chats ke beech random pause; number ka roz ka hadd (`group_send_daily_max`, 30) aur plan ka message quota; nayi number par WhatsApp ki apni pabandiyan; gateway 429 par agle UTC raat tak ruk jana; **dry-run ON ho to kuch nahi jata (items skipped)**; sirf-admin groups skip; **STOP wale lead ko kabhi nahi** (item "skipped"); 503 par auto-retry nahi.
- Number kisi aur group-send mein masroof ho to run **agle tick (15 s) tak ruka rehta hai**, 3 ghante tak.
- Number connected nahi / picture library se hat gayi / trial khatam / workspace suspend: run **skip** hota hai, History mein "did not run" + wajah, owner ko notification; schedule aage chalta hai.
- System 3 ghante se zyada band raha to purana run **der se nahi bheja jata** (missed likh diya jata hai).
- Media library campaign mein istemal hone wali picture delete nahi hone deti (409, campaign ka naam batati hai).
- Agent (MCP) campaign routes tak nahi pohanch sakta (`AGENT_ROUTES` mein nahi).
- Roles: viewer sirf padh sakta hai; operator+ banata/badalta hai. Har badlav `audit_log` mein (`gcampaign.create|update|pause|resume|skip|run-now|delete`).
- Hadd: workspace mein 20 unfinished campaigns, ek campaign mein 30 posts, 100 se kam chats (number ke roz ke hadd ke andar).

## Technical
| Cheez | Jagah |
|---|---|
| Model `GroupCampaign` + `group_sends.campaign_id/post_index` | `backend/app/models.py`, migration `0027_group_campaigns.py`; `also_status` column: `0028_group_campaign_status.py` |
| Schedule maths, validation, `launch`, `tick_campaigns`, `gcampaign_loop` | `backend/app/gcampaign.py` |
| API `/api/group-campaigns` (list, create, get, update, delete, `/preview`, `/{id}/pause|resume|skip|run-now`) | `backend/app/routers/gcampaigns.py` |
| Worker loop `gcampaigns` (har 15 s, `FOR UPDATE SKIP LOCKED`) | `backend/app/worker.py` |
| UI | `frontend/src/pages/Chats.tsx` (shell) + `frontend/src/components/chats/` (`Campaigns`, `CampaignEditor`, `GroupsView`, `SendsView`, `ChatsView`, `ChatSettings`, `AiSettings`) + `frontend/src/chats.css` |
| Tests | `backend/tests/test_gcampaign_units.py` (schedule, DST, rotation, validation) |

Schedule: `next_occurrence(after, "HH:MM", weekdays, tz, start, end)` (wall-clock waqt tz mein, DST ke baad bhi wahi ghanta). Rotation: `slot_index(n, next_index, repeat)`.

## Status ka technical raasta
`launch()` job par `status_note = "Status: waiting to be posted"` likhta hai (agar `also_status`). Worker ka `gcampaign_loop` har 15 s mein `claim_pending_statuses()` chalata hai: har queued job ko ek hi worker "being posted" claim karta hai (do baar Status nahi lagta), 30 minute se purani ko late post nahi karta, aur `groupsend.status_too()` (wahi function jo ek-dafa-wala group send bhi istemal karta hai) Status lagata hai aur nateeja `status_post_id` / `status_note` mein likhta hai. Status ka kaam alag task mein chalta hai, is liye dheema Status doosre campaigns ko nahi rokta.

## Status agent ke banaye one-time campaigns
Status AI Agent (docs/STATUS_AGENT.md) jab aap ke Approve par kisi post ko groups / logon ko bhejta hai to **ek-dafa ka campaign** banata hai: naam **"Agent: <headline>"**, ek post (post ki tayyar picture media library mein "Status: <headline>" naam se rakhi jati hai + caption), aap ke chune hue chats, ek hi din (start = end), `repeat` band, aur chune hue waqt par (ya "abhi" = agli 15 s ki tick) chalta hai; ek run ke baad khud "Finished" ho jata hai. Ye Chats & groups > Daily campaigns mein dikhta hai (pause / delete wahin se). Status alag, ordinary post ki tarah calendar par jata hai (campaign ka "Also post to Status" istemal nahi hota). Saare group-send ke qaide (pause, roz ka hadd, STOP, dry-run) wahi lagte hain.

## Jo abhi nahi hai
- Ek din mein kai pictures ek saath (album) nahi: aise ke liye doosra campaign banayein (alag waqt).
- Video / PDF campaign post mein nahi (sirf picture + text).
- Mahine ki tareekh ya "har 2 din" jaisa schedule nahi (sirf hafte ke din).
- Asli WhatsApp send is feature ke tests mein nahi hua (dry-run / nakli number); asli number par pehli dafa dry-run band kar ke 1-2 chats se aazmayein.

## Bhoolon se seekha (2026-12-03)
- **UTC ka jaal:** workspace ka timezone default UTC hota hai. Pehle campaign usi se banta tha, is liye '13:00' ka matlab Pakistan ke 18:00 ho gaya aur owner ko laga send nahi hua. Ab har campaign ka apna zone hai aur UTC par warning hai. PUT/POST /api/group-campaigns mein 	imezone (IANA naam, jaise Asia/Karachi; khali = workspace ka).
- **Race (group send):** message WhatsApp tak pohanch jata tha, lekin gateway ka webhook wahi message pehle chat-log mein likh deta to worker ka duplicate-key error item ki 'sent' halat bhi rollback kar deta aur item 10 minute baad 'failed - Unsure whether it was sent' ban jata. Ab 'sent' pehle commit hoti hai, phir log likha jata hai (groupsend._serve_one).

