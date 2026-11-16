# lead-bot (@m3dn1k_trrg_bot)

Бот заявок с сайта. Живёт на сервере, откуда виден Telegram (NL), сайт (RU VPS) Telegram не видит.

Поток: форма на сайте → `POST /api/lead` сохраняет черновик и отдаёт ссылку `https://t.me/m3dn1k_trrg_bot?start=<код>`
(код одноразовый, живёт 24 ч) → человек жмёт Start → бот забирает черновик `GET /api/lead/<код>` с заголовком
`X-Lead-Secret` (один раз) → задаёт 3 вопроса из `questions.json` → шлёт карточку владельцу.
Если сайт недоступен, бот всё равно опрашивает и шлёт карточку без текста формы.

Владелец: `/start` без кода от @m3dn1kkk или `/iamowner <код из data/owner_code.txt>`.
Пока владелец не задан, карточки копятся в `data/pending.jsonl` и уходят ему при регистрации.

## Запуск
```bash
cp .env.example .env   # LEAD_BOT_TOKEN, LEAD_PULL_SECRET (тот же, что в /opt/site/.env на сайте)
docker compose up -d --build
docker compose logs -f
```
Тесты: `python tests/test_flow.py` (нужен только stdlib).
`questions.json` — копия `../bot_questions.json`, тест следит, чтобы они совпадали.
