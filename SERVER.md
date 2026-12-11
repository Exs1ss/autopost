# Автопостер на своём сервере (VPS)

Тот же код можно запускать не в GitHub Actions, а на собственном сервере: `python -m bot.server`.
Всё то же самое — Telegram-бот, посты по ссылкам, оформление по примерам, публикация по графику. Отличия:

| | GitHub Actions | Свой сервер |
|---|---|---|
| Где работает | GitHub Actions, запуск раз в ~5 мин | ваш сервер, постоянно |
| Ответ бота | через 1–5 мин после «сна» | сразу |
| Ключи | секреты GitHub | файл `.env` на сервере |
| Картинки | коммит в репозиторий | свой домен **или** загрузка в репозиторий через API |
| Продление токенов | workflow раз в неделю | сам процесс раз в неделю |

> ⚠️ **Один бот — одна программа.** Токен Telegram-бота может обслуживать только одна копия.
> Прежде чем запускать сервер, выключите GitHub-версию: репозиторий → **Actions → «Telegram-бот и график»
> → ⋯ → Disable workflow** (и «Продление токенов» тоже). Иначе сообщения будут теряться, а посты — задваиваться.

---

## Что понадобится
- VPS с Ubuntu 22.04/24.04 (хватит 1 vCPU / 1 ГБ RAM).
- Ключи: `TELEGRAM_BOT_TOKEN`, `GEMINI_API_KEY`, `IG_ACCESS_TOKEN`, `THREADS_ACCESS_TOKEN`.
- Место для картинок — Meta скачивает их по публичной ссылке. Один из вариантов:
  - **А. Свой домен** (например `autopost.example.com`, A-запись на IP сервера). Картинки раздаёт сам бот, HTTPS — Caddy.
  - **Б. Без домена** — картинки загружаются в публичный репозиторий GitHub (`MEDIA_GITHUB_REPO` + `GH_PAT`
    с правом *Contents: Read and write* на этот репозиторий).

## Настройка `.env`
Скопируйте `.env.example` в `.env` и заполните. Главное:

```
TELEGRAM_BOT_TOKEN=...
GEMINI_API_KEY=...
IG_ACCESS_TOKEN=EAA...            # или IGAA...
IG_API_HOST=graph.facebook.com    # только для токена EAA...
IG_USER_ID=1784...                # только для токена EAA...
THREADS_ACCESS_TOKEN=THAA...

# вариант А
DOMAIN=autopost.example.com
MEDIA_BASE_URL=https://autopost.example.com
# или вариант Б
MEDIA_GITHUB_REPO=owner/repo
GH_PAT=github_pat_...
```

`TG_OWNER_ID` можно оставить пустым — после запуска напишите боту `/start`, и он запомнит вас.
Дальше ключи меняются прямо из бота: `/menu → 🤖 ИИ и ключи` (бот перепишет `.env`).

## Запуск через Docker (рекомендуется)
```bash
# на сервере
curl -fsSL https://get.docker.com | sh
git clone <ваш-репозиторий> autoposter && cd autoposter   # или скопируйте папку через scp
cp .env.example .env && nano .env

docker compose up -d --build                    # вариант Б (без домена)
docker compose --profile https up -d --build    # вариант А (свой домен + HTTPS)

docker compose logs -f bot                      # логи
docker compose restart bot                      # перезапуск
git pull && docker compose up -d --build        # обновление
```
Данные лежат рядом с проектом и переживают пересборку: `.env`, `config.yaml`, `state/`, `media/`.

## Сервер без Docker (systemd)
```bash
sudo apt update && sudo apt install -y python3 python3-venv git
sudo useradd -r -m -d /opt/autoposter autoposter
sudo -u autoposter git clone <ваш-репозиторий> /opt/autoposter
cd /opt/autoposter
sudo -u autoposter python3 -m venv .venv
sudo -u autoposter .venv/bin/pip install -r requirements.txt
sudo -u autoposter cp .env.example .env && sudo -u autoposter nano .env
sudo cp deploy/autoposter.service /etc/systemd/system/
sudo systemctl enable --now autoposter
journalctl -u autoposter -f          # логи
```
Для варианта А без Docker поставьте Caddy (`apt install caddy`) и пропишите в `/etc/caddy/Caddyfile`:
`autopost.example.com { reverse_proxy 127.0.0.1:8080 }`.

## Проверка на своём компьютере
```bash
python -m venv .venv && .venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -X utf8 tests/test_tgbot.py
.venv\Scripts\python -m bot.main --dry-run      # сделать пост без публикации
.venv\Scripts\python -m bot.server               # запустить бота (только если GitHub-версия выключена!)
```

## Как это устроено
- `bot/server.py` — главный процесс: Telegram (long polling), проверка графика раз в минуту,
  продление токенов раз в неделю, уборка старых черновиков, раздача `media/` (если задан `MEDIA_BASE_URL`).
- `bot/secrets_store.py` — где хранятся ключи (`.env` на сервере, секреты GitHub в Actions).
- `bot/hosting.py` — как картинки получают публичные ссылки.
- Остальное (`tgbot.py`, `pipeline.py`, `llm.py`, `slides.py`, `meta.py`…) — то же, что в GitHub-версии.
- Настройки — `config.yaml` (их удобнее менять из бота: `/menu`).

## Переезд с GitHub-версии
1. Выключите workflows в GitHub (см. предупреждение вверху).
2. Перенесите `config.yaml` и `state/history.json` из GitHub-версии, чтобы бот не повторял темы (в этой копии они уже есть на момент создания).
3. Заполните `.env`, запустите, напишите боту `/start` и `/check`.
