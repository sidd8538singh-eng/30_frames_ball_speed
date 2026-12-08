# Test Server deploy (yeh aapke liye hai, developer ko nahi bhejna)

Live Server ko haath mat lagana: wahan `git pull`, `docker compose` ya `scripts/deploy_digitalocean.sh` kuch
nahi chalana (script `docker compose down` karti hai, Live band ho jayega).

## 1. Code Test Server tak pahunchao

Latest changes abhi sirf aapke computer par hain. Commit karke GitHub par push karo (is folder ka `origin`:
`https://github.com/sidd8538singh-eng/30_frames_ball_speed.git`).

**Dhyan:** agar Live Server isi repo/branch se apne aap update hota hai, to `main` par push mat karo; alag
branch (`test`) par push karo.

## 2. Test Server par (Ubuntu + Docker)

Alag server sabse accha hai. Agar Live wale server par hi chalana ho to alag folder, alag port, aur kam se kam
8 GB RAM (warna Live slow ya band ho sakta hai).

```bash
cd /opt
git clone https://github.com/sidd8538singh-eng/30_frames_ball_speed.git cricket-test
cd cricket-test
```

Nayi API key banao (ise kisi ko chat/email mein mat bhejo):

```bash
openssl rand -hex 32
```

`.env` file banao (`nano .env`):

```
PORT=8001
CONTAINER_NAME=cricket-ball-speed-test
APP_API_KEY=<upar wali key>
APP_PUBLIC_BASE_URL=https://<test-server-address>
APP_REQUIRE_SETUP_VALIDATION=true
SETUP_VALIDITY_HOURS=4
APP_SETUP_QUEUE_LIMIT=20
```

Start karo:

```bash
mkdir -p storage cricket_ball_speed/storage/temp
sudo chown -R 1000:1000 storage cricket_ball_speed/storage
docker compose up -d --build
curl http://localhost:8001/health
```

## 3. HTTPS

PHP ko HTTPS URL do. Domain ke liye Nginx + Certbot: `DEPLOYMENT.md` ka section 5 (port `8000` ki jagah `8001`,
aur upload size 200 MB se zyada). Bina HTTPS ke key aur videos khule jaate hain.

## 4. Check karo aur package banao (apne computer se)

```powershell
python scripts/check_test_server.py --url https://<test-server-address>
```

Key poochega (screen par nahi dikhegi). Saare check `PASS` hone chahiye. Isse
`app_developer_package.zip` dobara banti hai: usme URL, deployment confirmation aur Test Server ke asli
responses apne aap bhar jaate hain.

Ground par recorded video ho to PASS aur speed wale asli responses bhi aa jayenge:

```powershell
python scripts/check_test_server.py --url https://<test-server-address> --setup-video setup.mp4 --delivery-video ball.mp4
```

## 5. Bhejo

1. `app_developer_package.zip` developer ko bhejo.
2. API key **alag se**, kisi secure tareeke se (password manager share ya one-time secret link). Zip, email
   body ya WhatsApp message mein mat daalo.
