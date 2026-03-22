# 🚀 vscale-cf

> DNS-записи переезжают с Vscale (Selectel) на Cloudflare. Без боли, без ручного копипаста. Чистый вайб ✨

## 🤔 Что это вообще?

Скрипт для миграции DNS с **Vscale** (API v1) на **Cloudflare**. Выгружает все домены и записи, сравнивает с тем что уже есть в CF, показывает дифф и докидывает недостающее. Полный автомат, никакого кринжа.

## 🔥 Фичи

- 📦 **Экспорт** — выгружает все DNS-записи из Vscale в JSON (бэкап — это база)
- 🔍 **Сравнение** — показывает что совпадает, что отличается, что отсутствует
- ⚡ **Синхронизация** — докидывает недостающие записи в Cloudflare
- 🛡️ **Безопасно** — бэкапы обоих провайдеров перед любыми изменениями
- 🎯 **Поддержка** — A, AAAA, CNAME, MX, TXT, SRV, CAA, SSHFP, NS

## 📋 Как юзать

### 1. Поставить зависимости

```bash
python -m venv venv
venv\Scripts\activate      # Windows
pip install requests
```

### 2. Задать токены

```bash
# Windows (PowerShell)
$env:VSCALE_TOKEN = "ваш_токен_vscale"
$env:CLOUDFLARE_TOKEN = "ваш_токен_cloudflare"

# Linux/Mac
export VSCALE_TOKEN="ваш_токен_vscale"
export CLOUDFLARE_TOKEN="ваш_токен_cloudflare"
```

### 3. Запустить

```bash
# 👀 Просто глянуть что в Vscale
python migrate_dns.py --export-only

# 🔍 Сравнить Vscale vs Cloudflare (дефолт)
python migrate_dns.py

# ⚡ Синхронизировать — добавить недостающее в CF
python migrate_dns.py --sync
```

## 📊 Пример вывода

```
Domain: example.com
──────────────────────────────────────────────────
  [OK]  A      example.com          -> 1.2.3.4
  [~~]  MX     example.com          -> VS: 10 mail.ex.com | CF: 20 mail.ex.com
  [++]  TXT    _dmarc.example.com   -> v=DMARC1;...
  [??]  A      new.example.com      -> 5.6.7.8
──────────────────────────────────────────────────
Итого: 15 совпадают, 1 отличается, 1 отсутствует в CF
```

| Символ | Значение |
|--------|----------|
| `[OK]` | ✅ Совпадает — запись есть и там, и там |
| `[~~]` | ⚠️ Отличается — есть в обоих, но content разный |
| `[++]` | ➕ Только в Vscale — надо добавить в CF |
| `[??]` | ❓ Только в CF — добавлено вручную, не трогаем |

## 📁 Структура бэкапов

```
backup/
└── example.com/
    ├── vscale_20260322_220208.json
    └── cloudflare_20260322_220208.json
```

Каждый запуск — свежий бэкап. Ничего не теряется, всё под контролем 💅

## ⚠️ Что пропускается

- **SOA** — Cloudflare сам рулит
- **NS на apex** — тоже CF территория
- Vscale **ALIAS** → конвертится в **CNAME** (CF делает flattening)

## 🛠️ Стек

- Python 3.10+
- `requests`
- Vscale API v1 (`api.vscale.io`)
- Cloudflare API v4

## 📝 Лицензия

MIT — бери, юзай, форкай. Это же open source, бро 🤙

---

*Сделано с помощью Claude Code 🤖 — вайб-кодинг во всей красе*
