# Deployment: Azure (backend) + Netlify (frontend), sab se kam kharch

Roman Urdu mein, kyunke ye aap ke chalane ke liye hai. Commands waise ke waise copy karein.

```
Browser ──► Netlify: example.com (Astro) | app.example.com (React) | admin.example.com (React admin)   [static, free]
                │  fetch + cookie (CORS, same-site)
                ▼
          api.example.com ──► Azure VM B2pts_v2 (Arm, 4 GB): caddy, api, worker, redis, wa-gateway, searxng
                                   │ TLS 5432
                                   ▼
                         Azure Database for PostgreSQL Flexible Server B1ms   (connectflow + openwa)
          Media files: Cloudinary         Email: Resend         Login: Clerk
```

Files: `infra/docker-compose.azure.yml`, `infra/Caddyfile.api`, `infra/azure.env.example`, `infra/dbadmin.env.example`, `infra/scripts/backup-azure.sh`, `frontend/netlify.toml`, `website/netlify.toml`.

## Kharch aur free-tier (Microsoft ke page ke mutabiq, deploy se pehle dobara dekh lein)
- Azure free account: **$200 credit 30 din ke liye**, aur **12 mahine**: 750 ghante B2pts v2 (Arm) VM, 750 ghante PostgreSQL Flexible **B1MS** + 32 GB storage + 32 GB backup. Sirf **naye** Azure customers; non-prepaid card.
- Free trial wale ko **30 din ke andar Pay-as-you-go par jana** hota hai, warna 12 mahine wali free services nahi milti. Upgrade ke baad free hadd se upar jo cheez ho wo bill hoti hai.
- **12 mahine baad VM aur DB ka asli bill shuru.** Calendar mein month-10 ka reminder lagayein aur [Azure Pricing Calculator](https://azure.microsoft.com/pricing/calculator/) se hisaab karein.
- **Budget alert zaroor:** Azure portal > Cost Management > Budgets > $5 aur $10 par email alert.
- Netlify Free: 300 credits/mahina (hard cap: khatam hone par site pause). 3 chhoti static sites ke liye kaafi.

## Pehle se chahiye
1. Domain (Cloudflare Registrar / Namecheap). DNS Cloudflare par rakhein, records **DNS-only (grey cloud)**.
2. Azure subscription (free trial: portal.azure.com > "Start with an Azure free trial").
3. Netlify, Clerk (production), Resend, Cloudinary accounts. DeepSeek key.
4. Laptop par: SSH key (`ssh-keygen -t ed25519`), Azure CLI (`winget install Microsoft.AzureCLI`).

## Step 1: Azure resources (az CLI ya portal)
```bash
az login
az account show                                   # sahi subscription?
REGION=centralindia      # kisi bhi aise region mein jahan B2pts_v2 aur PostgreSQL Flexible B1ms dono milte hon (portal mein check karein)
az group create -n connectflow-rg -l $REGION

# VM (Ubuntu 24.04 ARM64). Image URN na mile to: az vm image list --publisher Canonical --offer ubuntu-24_04-lts --all -o table
az vm create -g connectflow-rg -n cf-vm --image Canonical:ubuntu-24_04-lts:server-arm64:latest \
  --size Standard_B2pts_v2 --admin-username cfadmin --ssh-key-values ~/.ssh/id_ed25519.pub \
  --public-ip-sku Standard --public-ip-address-allocation static --os-disk-size-gb 64 --storage-sku StandardSSD_LRS
az vm open-port -g connectflow-rg -n cf-vm --port 80  --priority 1010
az vm open-port -g connectflow-rg -n cf-vm --port 443 --priority 1020
# SSH (port 22) ko sirf apni IP tak mehdood karein: NSG mein rule "default-allow-ssh" ka source = aap ki public IP
```
VM ki public IP note karein (`az vm show -d -g connectflow-rg -n cf-vm --query publicIps -o tsv`).

PostgreSQL (free offer wala B1ms, usi region mein):
```bash
az postgres flexible-server create -g connectflow-rg -n cf-pg-<koi-unique-naam> -l $REGION \
  --tier Burstable --sku-name Standard_B1ms --storage-size 32 --version 16 \
  --admin-user cfadmin --admin-password '<lambi-random-password>' --public-access <VM_PUBLIC_IP> --yes
```
`--public-access <VM_IP>` sirf VM ki IP ko firewall mein kholta hai. TLS Azure par default lazmi hai. "Allow Azure services" ya 0.0.0.0-255.255.255.255 **kabhi na kholein**.
Portal mein check: server > Overview par SKU `Standard_B1ms`; Cost Management mein free meters.

## Step 2: VM tayyar karna
```bash
ssh cfadmin@<VM_IP>
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
curl -fsSL https://get.docker.com | sudo sh && sudo usermod -aG docker cfadmin && exit      # dobara ssh karein
sudo apt-get install -y git rclone                                                            # rclone: offsite backup ke liye
git clone https://github.com/FurqanRaza4343/connectFlow_system.git && cd connectFlow_system/infra
```
Firewall (UFW) optional: `sudo ufw allow 22,80,443/tcp && sudo ufw enable` (Azure NSG pehle se hai).

## Step 3: DNS
`api.example.com` A record -> VM IP (grey cloud). Caddy TLS certificate khud le lega (port 80/443 khule hon).

## Step 4: `.env` (sirf server par)
```bash
cp azure.env.example .env && nano .env
```
Har khali jagah bharein. Secrets fresh banayein: `openssl rand -hex 32` (JWT_SECRET, OPENWA_WEBHOOK_SECRET, SEARXNG_SECRET, BACKUP_PASSPHRASE), `ENCRYPTION_KEY` ke liye `docker run --rm python:3.12-slim sh -c "pip -q install cryptography && python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'"`.
**Lazmi:** `COOKIE_SECURE=true`, `AI_GLOBAL_DAILY_CAP>0`, `ENCRYPTION_KEY`, `CORS_ORIGINS` (exact https origins), `STORAGE_BACKEND=cloudinary` + `CLOUDINARY_URL`. Warna API start hi nahi hoti (ye jaan-boojh kar hai).
`CF_DB_PASSWORD` sirf huroof aur hindsay rakhein (wo `DATABASE_URL` mein jata hai).

## Step 5: Database roles (sirf ek baar)
```bash
cp dbadmin.env.example .env.dbadmin && nano .env.dbadmin     # Azure admin login (PGUSER, PGPASSWORD)
docker compose -f docker-compose.azure.yml --profile init run --rm gateway-db-init
shred -u .env.dbadmin                                          # admin password server par na rahe
```
Ye `connectflow` aur `openwa` roles + databases banata hai.

## Step 6: Purana data (One Group wale local DB se) Azure par
Local laptop par (Docker chalta ho):
```bash
cd infra && docker compose exec -T postgres pg_dump -U connectflow -Fc connectflow > ../backups/to-azure.dump
# server par copy: scp ../backups/to-azure.dump cfadmin@<VM_IP>:~/
```
Server par:
```bash
docker run --rm -i -e PGSSLMODE=require postgres:16-alpine pg_restore --no-owner --role=connectflow -d "postgresql://connectflow:<CF_DB_PASSWORD>@<PG_HOST>:5432/connectflow" < ~/to-azure.dump
```
(API pehli bar start hone par `alembic upgrade head` khud chalata hai; agar dump pehle hi latest hai to kuch nahi badalta.) Fresh start chahiye to ye step chhor dein.

## Step 7: Start
```bash
docker compose -f docker-compose.azure.yml up -d --build        # pehli bar arm64 par build mein kuch minute lagte hain
docker compose -f docker-compose.azure.yml ps
docker compose -f docker-compose.azure.yml logs -f --tail 100 api
curl -s https://api.example.com/api/health/ready                 # db + redis + gateway: 200
```
Agar api "too many connections" kahe: `.env` mein `DB_POOL_SIZE=3`, `DB_MAX_OVERFLOW=1`, `GATEWAY_DB_POOL=3` karein. Agar build arm64 par kisi package par fail ho (resvg_py, Pillow...) to mujhe error dikhayein.

## Step 8: Netlify (3 sites, ek hi GitHub repo)
| Site | Base directory | Env variables | Domain |
|---|---|---|---|
| website | `website` | `PUBLIC_APP_URL=https://app.example.com`, `PUBLIC_SITE_URL=https://example.com` | `example.com` |
| app | `frontend` | `SITE_KIND=app`, `VITE_API_BASE=https://api.example.com`, `VITE_SITE_URL=https://example.com` | `app.example.com` |
| admin | `frontend` | `SITE_KIND=admin`, `VITE_API_BASE=https://api.example.com`, `VITE_SITE_URL=https://example.com` | `admin.example.com` |

Build command aur publish directory `netlify.toml` se aati hain. Domain Netlify mein add karein, DNS mein CNAME (Cloudflare: grey cloud). **Custom domain zaroori hai:** `*.netlify.app` par cookie cross-site ho jati hai aur login nahi chalega.

## Step 9: Clerk, Resend, Stripe
- **Clerk:** Production instance banayein, domain `example.com` verify (DNS records), `pk_live`/`sk_live` `.env` mein, `CLERK_AUTHORIZED_PARTIES` = app aur admin origins. Allowed origins/redirects mein dono URL.
- **Resend:** domain verify (SPF/DKIM), `SMTP_FROM` usi domain par.
- **Stripe (agar chahiye):** live keys, webhook `https://api.example.com/api/stripe/webhook` (6 events, `docs/BILLING.md`).
Har `.env` badalne ke baad: `docker compose -f docker-compose.azure.yml up -d api worker`.

## Step 10: Test (is order mein)
1. `https://example.com` khule, "Log in" `app.` par le jaye.
2. `app.example.com`: Clerk se login; page refresh par login barqarar (cookie `api.example.com` par). Browser DevTools > Application > Cookies.
3. Number add, QR scan, test message, inbox mein reply.
4. Asset upload (Cloudinary) aur dobara download/preview.
5. Admin: `admin.example.com` (2FA production mein lazmi).
6. Kisi aur site se API par POST bheinjein: **403** aana chahiye (CSRF allowlist).
7. `LEGACY_LOGIN_ENABLED=false` sirf tab jab Clerk se platform-admin login chal chuka ho.

## Backup
```bash
cd ~/connectFlow_system/infra && ./scripts/backup-azure.sh        # roz: crontab -e  ->  30 3 * * * cd ~/connectFlow_system/infra && ./scripts/backup-azure.sh >> ~/backup.log 2>&1
```
Offsite: `rclone config` (Azure Blob / Backblaze B2 / Google Drive) phir `.env` mein `RCLONE_REMOTE=remote:connectflow`. Azure ka apna 7-din point-in-time restore alag se hai. Mahine mein ek baar dump ko scratch database mein restore karke dekhein.

## Funding aane par
- DB: wohi Flexible Server upgrade karein (General Purpose, high availability) — data move nahi hota.
- VM: bara size (B4/D-series) ya gateway ko alag VM par; `GATEWAY_MAX_SESSIONS` badhayein.
- Netlify static hi rahe ya Azure Static Web Apps: dono theek.
