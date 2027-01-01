# Twilio WhatsApp Notifications - Quick Start Guide

## 5-Minute Setup

### Step 1: Create Twilio Account
1. Visit https://www.twilio.com/try-twilio
2. Sign up and verify your phone number
3. From Console, copy:
   - Account SID
   - Auth Token
   - WhatsApp From number (e.g., `whatsapp:+14155238886`)

### Step 2: Enable Your WhatsApp Number
Send this message to Twilio's number:
```
join XXXXXX
```
(Replace XXXXXX with your Twilio sandbox code from WhatsApp settings)

### Step 3: Update `.env` File
Edit `.env` in project root and add:
```env
TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TWILIO_AUTH_TOKEN=your_token_here
TWILIO_WHATSAPP_FROM=whatsapp:+14155238886
USER_WHATSAPP_TO=whatsapp:+919560333547
```

### Step 4: Install & Restart
```bash
pip install -r requirements_fresh.txt
# Restart your FastAPI server
```

You should see in console:
```
✓ Twilio WhatsApp notifications enabled
```

## Test It
```bash
curl -X POST http://localhost:8000/api/notifications/test
```

You'll receive a test message on WhatsApp in seconds!

## Check Status
```bash
curl http://localhost:8000/api/notifications/status
```

Response shows if notifications are enabled and last alert sent.

## What You'll Get

### When Order is Placed
```
🟢 ORDER PLACED
Strike: ₹25300
Premium: ₹95
Mode: SWING
Entry: ₹95, Target: ₹60, SL: ₹76
Time: 09:45:23
```

### When Target is Hit
```
📈 TARGET HIT!
Strike: ₹25300
Entry: ₹95, Exit: ₹58
P&L: ₹3900 (ROI: 41.5%)
Time: 10:15:45
```

### When Stop Loss is Hit
```
📉 STOP LOSS HIT!
Strike: ₹25300
Entry: ₹95, Exit: ₹76
P&L: -₹1560 (ROI: -16.4%)
Time: 10:20:30
```

## Troubleshooting

| Problem | Solution |
|---------|----------|
| "notifications disabled" | Check `.env` has TWILIO_ACCOUNT_SID and TOKEN |
| No message received | Send "join [code]" to Twilio number again |
| Test endpoint fails | Verify credentials in `.env` are exact copies from Twilio |
| Messages delayed | Normal - Twilio takes 1-3 seconds for delivery |

## Where Notifications Are Sent

1. **Order Placed** - Every time a trade is opened (auto or manual)
2. **Position Closed** - When P&L is realized (target or stop loss)

Both are automatic - no code changes needed!

## Go to Production Later

For unlimited messages, request production access in Twilio Console:
- Get a WhatsApp Business number
- Update `TWILIO_WHATSAPP_FROM` in `.env`
- Cost: ~$0.005/message

## Files Modified

- `.env` - Added Twilio credentials
- `requirements_fresh.txt` - Added twilio + python-dotenv
- `app_fresh/main.py` - Added notification integration

See `TWILIO_WHATSAPP_SETUP.md` for detailed documentation.
