# Delivery Bot (Telegram)

Async Telegram bot using python-telegram-bot v21+ that collects a prescription, phone, and location from a customer, forwards to an admin channel for approval, handles pricing, payment receipt, and completion.

## Features
- /start → ask for prescription (photo or document)
- Collects phone and location
- Forwards order to admin channel with Approve/Reject buttons
- Admin sets price; customer confirms & uploads payment receipt
- Admin confirms payment; customer marks Done

## Requirements
- Python 3.10+
- A Telegram Bot token from BotFather
- A private admin channel/group ID (e.g., `-1001234567890`)

## Install
```bash
python -m venv .venv
. .venv/Scripts/activate  # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Configure
Set environment variables or edit constants in `bot.py`:
- `BOT_TOKEN` (or replace `YOUR_BOT_TOKEN`)
- `ADMIN_CHANNEL_ID` (or replace `ADMIN_CHANNEL_ID`)

On Windows PowerShell:
```powershell
$env:BOT_TOKEN = "123456:ABC..."
$env:ADMIN_CHANNEL_ID = "-1001234567890"
```

## Run
```bash
python bot.py
```

## Notes
- This bot stores state in memory; restart clears state.
- Ensure the bot is a member/admin of the admin channel/group so it can post messages and buttons. 