# Автопостер: Instagram-карусели + Threads

**Бот** сам пишет посты с помощью ИИ, рисует карусели и публикует их в Instagram и Threads по вашему графику.
**Приложение для Windows** (`Autoposter.exe`) — пульт управления: в нём вы меняете тему, график, оформление, ключи и запускаете пост вручную.

Бот работает на серверах GitHub, поэтому **компьютер включать не нужно** — приложение можно закрыть.

## Сколько стоит — ничего

| Что | Цена |
|---|---|
| GitHub Actions (здесь работает бот и собирается exe) | бесплатно для публичных репозиториев |
| Google Gemini (пишет тексты) | бесплатный тариф, для 1–3 постов в день лимитов хватает с запасом |
| API Instagram и Threads | бесплатно |
| Приложение | бесплатно, собирается из этого же репозитория |

> На бесплатном тарифе Google может использовать запросы к Gemini для улучшения своих моделей. Для постов в соцсети это обычно не важно.

---

## Шаг 1. Instagram и Threads
- Instagram → **Настройки → Тип аккаунта и инструменты → Переключиться на профессиональный аккаунт** (Автор или Бизнес, бесплатно).
- Если профиля в Threads ещё нет, войдите в Threads с этим Instagram.

## Шаг 2. Бесплатный ключ Gemini
Откройте **aistudio.google.com/apikey**, войдите через Google, нажмите **Create API key** и скопируйте ключ. Карта не нужна.

## Шаг 3. Токены Instagram и Threads (Meta)
> Интерфейс Meta иногда меняется, названия кнопок могут немного отличаться.

1. **developers.facebook.com → My Apps → Create App**.
2. Добавьте сценарии (use case) **Instagram API** (вариант *API setup with Instagram login*) и **Access the Threads API**.
3. Права: Instagram — `instagram_business_basic`, `instagram_business_content_publish`; Threads — `threads_basic`, `threads_content_publish`.
4. **App roles → Roles**: добавьте свои аккаунты как *Instagram Tester* и *Threads Tester* и примите приглашения:
   - Instagram: *Настройки → Приложения и сайты → Приглашения тестировщиков*;
   - Threads: *Настройки → Аккаунт → Разрешения для сайтов → Приглашения*.

   Для своих аккаунтов проверка приложения Meta (App Review) не нужна.
5. Instagram: в настройках API нажмите **Generate token** у своего аккаунта. Threads: **User Token Generator** в настройках сценария.

Если токен выдан на 1 час, обменяйте его на 60-дневный, открыв в браузере:
```
https://graph.instagram.com/access_token?grant_type=ig_exchange_token&client_secret=СЕКРЕТ_ПРИЛОЖЕНИЯ&access_token=ТОКЕН
https://graph.threads.net/access_token?grant_type=th_exchange_token&client_secret=СЕКРЕТ_ПРИЛОЖЕНИЯ&access_token=ТОКЕН
```

## Шаг 4. Репозиторий на GitHub
1. Зарегистрируйтесь на github.com → **New repository** → **Public** → Create.
   > Публичный — потому что Instagram скачивает картинки по открытой ссылке. Ключи хранятся в секретах, их никто не увидит.
2. **Add file → Upload files** → перетащите всё *содержимое* папки `autoposter`. Проверьте, что загрузилась скрытая папка `.github` (на Mac скрытые файлы показывает **Cmd+Shift+.**). Нажмите **Commit changes**.
3. **Settings → Actions → General → Workflow permissions → Read and write permissions → Save**.
4. Откройте вкладку **Actions**. Если GitHub спросит, разрешить ли workflows, — разрешите.

## Шаг 5. Скачайте приложение
После загрузки файлов GitHub сам соберёт exe (5–7 минут; ход сборки — **Actions → «Сборка приложения для Windows»**).
Готовый файл: на главной странице репозитория справа **Releases → «Автопостер — приложение для Windows» → Autoposter.exe**.

> Windows может показать «Система Windows защитила ваш компьютер» — у приложения нет платной цифровой подписи.
> Нажмите **Подробнее → Выполнить в любом случае**. Код приложения открыт: `app/autoposter_app.py`.

## Шаг 6. Настройка в приложении
1. **Подключение.** Приложение попросит токен GitHub. Нажмите «Создать токен GitHub» → *Fine-grained token*:
   - Repository access → *Only select repositories* → ваш репозиторий;
   - Permissions → Repository permissions → **Contents, Actions, Secrets: Read and write**;
   - Expiration — максимальный срок.

   Приложение предложит сохранить этот токен как `GH_PAT` — соглашайтесь: так бот сам продлевает токены Instagram и Threads каждые 60 дней.
2. **ИИ и ключи** — вставьте ключ Gemini, токены Instagram и Threads, у каждого нажмите «Сохранить».
3. **Тема и контент**, **График**, **Оформление** — настройте под себя → **Сохранить настройки**.
4. **Публикации → Пробный пост** — через 1–2 минуты откроется окно со слайдами и текстами. Ничего не публикуется.
5. Всё нравится → **Опубликовать сейчас** или просто ждите времени по графику.

---

## Как это работает
- Каждые 30 минут GitHub запускает бота. Бот смотрит график в `config.yaml` и, если пора, публикует. Поэтому пост выходит в течение примерно получаса после заданного времени (GitHub иногда задерживает запуск ещё на 10–20 минут).
- Каждое время из графика публикуется один раз. Если одна соцсеть дала ошибку, бот попробует ещё раз при следующем запуске (максимум 2 попытки).
- История публикаций — в приложении на вкладке «Публикации» и в файле `state/history.json`.
- Картинки хранятся в репозитории 21 день, потом удаляются автоматически.
- Если основная модель Gemini недоступна или упёрлась в лимит, бот переключается на запасные (`ai.fallback_models` в `config.yaml`).

## Ограничения платформ
- Instagram: в карусели 2–10 картинок (только JPEG), подпись до 2200 символов, до 30 хэштегов, не больше 50 публикаций через API в сутки.
- Threads: текст до 500 символов, не больше 250 публикаций через API в сутки, не больше 5 ссылок в посте.
- ИИ не знает свежих новостей — их добавляйте в «Очередь тем».

## Без приложения
Всё то же самое можно менять прямо на GitHub: файл `config.yaml` (значок карандаша), секреты — в *Settings → Secrets and variables → Actions*, ручной запуск — *Actions → Автопостинг → Run workflow*.

## Для разработчика
```bash
pip install -r requirements.txt            # бот
python -m bot.main --dry-run               # сгенерировать и нарисовать без публикации (нужен GEMINI_API_KEY в .env)
python -m bot.tokens check                 # проверить токены Meta
pip install -r app/requirements.txt
python app/autoposter_app.py               # приложение из исходников
python tests/test_flow.py                  # тесты бота (без сети)
python tests/test_github_api.py            # тест клиента GitHub (без сети)
```

```
bot/main.py              — основной сценарий
bot/schedule.py          — график публикаций
bot/llm.py               — ИИ: Gemini / Claude / OpenAI-совместимые
bot/slides.py            — рисование слайдов
bot/meta.py              — API Instagram и Threads
bot/hosting.py           — публичные ссылки на картинки
bot/tokens.py            — проверка и продление токенов
app/autoposter_app.py    — приложение-пульт
app/github_api.py        — работа с GitHub из приложения
config.yaml              — все настройки
.github/workflows/       — автопостинг, продление токенов, сборка exe
```
