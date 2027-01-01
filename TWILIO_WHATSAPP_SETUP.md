# Twilio WhatsApp Notification System Setup Guide

This document explains how to set up Twilio WhatsApp notifications for the Nifty trading dashboard.

## What It Does

The Twilio integration sends real-time WhatsApp alerts for:
- **Order Placed**: When a trade is auto-fired or manually executed
- **Target Hit**: When a position reaches the profit target
- **Stop Loss Hit**: When a position hits the stop loss level

## Setup Steps

### 1. Get Twilio Credentials

1. Go to https://www.twilio.com/try-twilio
2. Sign up for a free Twilio account
3. From the Twilio Console Dashboard, copy:
   - **Account SID**: Found at the top of console
   - **Auth Token**: Found next to Account SID

### 2. Enable WhatsApp Sandbox

1. In Twilio Console, navigate to **Messaging > Try it Out > WhatsApp**
2. Click **Get Started with WhatsApp**
3. Copy the "Join Code" (format: `join XXXXXX`)
4. Copy the **From number** (e.g., `whatsapp:+14155238886`)

### 3. Join WhatsApp Sandbox

1. Send this message from your WhatsApp to the Twilio number:
   ```
   join [sandbox-code]
   ```
   Example: `join gentle-monkey`

2. Twilio will respond: "You have joined the sandbox"
3. Your number is now activated for WhatsApp messaging

### 4. Update Environment Variables

Update the `.env` file in the project root with your credentials:

```env
# Twilio WhatsApp Integration
TWILIO_ACCOUNT_SID=your_actual_account_sid_here
TWILIO_AUTH_TOKEN=your_actual_auth_token_here
TWILIO_WHATSAPP_FROM=whatsapp:+14155238886  # Your sandbox number from Twilio
USER_WHATSAPP_TO=whatsapp:+919560333547     # Your WhatsApp number
```

**Example values:**
```env
TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TWILIO_AUTH_TOKEN=your_auth_token_1234567890abcdef
TWILIO_WHATSAPP_FROM=whatsapp:+14155238886
USER_WHATSAPP_TO=whatsapp:+919560333547
```

### 5. Install Dependencies

Run:
```bash
pip install -r requirements_fresh.txt
```

This installs:
- `twilio==8.10.0` - Twilio Python SDK
- `python-dotenv==1.0.0` - Environment variable loader

### 6. Restart the Application

The WhatsApp integration is now active! When you restart the app, you should see:
```
✓ Twilio WhatsApp notifications enabled
```

## Features Implemented

### Auto-Firing Orders
When an order is placed automatically or manually:
```
🟢 ORDER PLACED

Strike: ₹25300
Premium: ₹95
Mode: SWING
Type: CE

Entry: ₹95
Target: ₹60
SL: ₹76

Quantity: 3
Time: 09:45:23
```

### Target Hit
When profit target is reached:
```
📈 TARGET HIT!

Strike: ₹25300
Mode: SWING
Type: CE

Entry: ₹95
Exit: ₹58

P&L: ₹3900
ROI: 41.5%

Time: 10:15:45
```

### Stop Loss Hit
When stop loss is triggered:
```
📉 STOP LOSS HIT!

Strike: ₹25300
Mode: SWING
Type: CE

Entry: ₹95
Exit: ₹76

P&L: -₹1560
ROI: -16.4%

Time: 10:20:30
```

## API Endpoints

### Check Notification Status
```bash
curl http://localhost:8000/api/notifications/status
```

Response:
```json
{
  "whatsapp_enabled": true,
  "phone": "+919560333547",
  "from_number": "+14155238886",
  "last_alert": {
    "timestamp": "2025-01-02T15:30:45.123456",
    "message": "🟢 ORDER PLACED...",
    "message_id": "SM1234567890abcdef",
    "status": "sent"
  },
  "account_configured": true
}
```

### Send Test Notification
```bash
curl -X POST http://localhost:8000/api/notifications/test
```

Response:
```json
{
  "status": "sent",
  "message_id": "SM1234567890abcdef",
  "timestamp": "2025-01-02T15:30:45.123456"
}
```

## Troubleshooting

### "WhatsApp notifications disabled"
- Check that `.env` file has `TWILIO_ACCOUNT_SID` and `TWILIO_AUTH_TOKEN`
- Verify credentials are correct (copy from Twilio Console)
- Ensure you didn't add extra spaces or quotes

### Messages not being sent
1. Check console output for error messages
2. Verify your number has joined the WhatsApp Sandbox:
   - Send `join [code]` again to +14155238886
3. Check Twilio Console > Message Logs for failed deliveries
4. Test with the `/api/notifications/test` endpoint

### "WhatsApp Fallback" messages
- This means Twilio client is not initialized
- Check your credentials in `.env` file
- Run the test endpoint to see detailed error

### Rate Limiting
- Twilio sandbox is for testing (up to 100 messages/day for free tier)
- Upgrade to production WhatsApp Business Account for unlimited messages
- Cost: ~$0.005-0.01 per message (varies by region)

## Upgrading to Production

When ready to use in production:

1. **Request Production Access** in Twilio Console
2. **Get WhatsApp Business Number** from Twilio
3. **Update `.env`**:
   ```env
   TWILIO_WHATSAPP_FROM=whatsapp:+your_business_number
   ```
4. **No code changes needed** - same integration works with production numbers

## Code Integration Points

The Twilio integration is automatically called at these points:

1. **Order Placed** - `auto_fire_trades()` endpoint (line ~1950)
   - Sends when new trade is opened
   
2. **Position Closed** - `close_position()` endpoint (line ~3600)
   - Sends when position hits target or stop loss
   
3. **Manual Order Placement** - Any endpoint that calls `send_whatsapp_notification()`

## Fallback Behavior

If Twilio is not configured:
- Messages are logged to console as `[WhatsApp Fallback]`
- No errors are thrown
- App continues to work normally
- Useful for development/testing without Twilio

## Environment Variable Reference

```env
# Required for WhatsApp notifications
TWILIO_ACCOUNT_SID=your_sid      # From Twilio Console
TWILIO_AUTH_TOKEN=your_token     # From Twilio Console

# Optional - uses defaults if not set
TWILIO_WHATSAPP_FROM=whatsapp:+14155238886    # Twilio sandbox/business number
USER_WHATSAPP_TO=whatsapp:+919560333547       # Your WhatsApp number
```

## Success Criteria

After setup, you should see:

✅ Twilio integration enabled message on app startup
✅ Test notification arrives on WhatsApp within 2 seconds
✅ Status endpoint returns `whatsapp_enabled: true`
✅ Order placed notifications send with timestamps
✅ Target/SL hit notifications show P&L and ROI
✅ Console shows "✓ WhatsApp sent (SID: SMxxxx)" for each message

## Support

For issues with Twilio:
- Check Twilio Message Logs: https://console.twilio.com/
- Verify WhatsApp Business number is active
- Ensure user WhatsApp number has joined sandbox

For issues with integration:
- Check app console for errors
- Verify `.env` file exists and is readable
- Run test endpoint to see detailed error messages
