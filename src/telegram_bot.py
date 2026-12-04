import os
import time
import requests
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)
from database import init_db, save_order

# محاولة استيراد الوكيل الحقيقي (agent.py) إذا كان موجوداً
try:
    from agent import ask_agent
except ImportError:
    # دالة مؤقتة للتجربة فقط لحين إضافة ملف agent.py من الفريق
    def ask_agent(user_id: int, message: str) -> dict:
        return {
            "reply": (
                f"🤖 (Temporary reply - agent.py not connected yet)\n"
                f"I received: \"{message}\"\n\n"
                "📋 Sample Plan:\n"
                "• Order: ORD-101 (200 units)\n"
                "• Machine: M1 (10:00 - 14:00)\n"
                "• Solar: 40 kWh | Grid: 0 kWh | Cost: 0.00 JOD\n\n"
                "Do you approve?"
            ),
            "needs_approval": True,
            "approval_data": {
                "order_id": "ORD-101",
                "machine_id": "M1",
                "units": 200,
                "deadline": "Tomorrow 4 PM",
            },
        }


load_dotenv()
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
FACTORY_URL = os.getenv("FACTORY_URL", "http://127.0.0.1:5000")

# حفظ الخطط التي تنتظر ضغطة المدير
PENDING_APPROVALS = {}


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Hi! I'm SolarFlow AI.\n"
        "Send me any message in plain English (add order, edit order, cancel, or ask about orders)."
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """نقل رسالة المدير كما هي إلى الوكيل، وعرض رد الوكيل كما هو"""
    user_id = update.effective_user.id
    user_text = update.message.text

    # 1. إرسال الرسالة للوكيل وانتظار رده
    result = ask_agent(user_id, user_text)
    reply_text = result.get("reply", "Sorry, I could not process that.")

    # 2. إذا كان الرد عادياً (سؤال، عرض طلبيات، تحية...) -> أرسله فقط
    if not result.get("needs_approval"):
        await update.message.reply_text(reply_text)
        return

    # 3. إذا كان الرد خطة تحتاج موافقة -> أضف زرّي الموافقة والرفض
    approval_id = f"APR-{int(time.time()) % 10000}"
    PENDING_APPROVALS[approval_id] = result["approval_data"]

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Approve & Start", callback_data=f"approve:{approval_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"reject:{approval_id}"),
            ]
        ]
    )
    await update.message.reply_text(reply_text, reply_markup=keyboard)


async def handle_decision(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """معالجة ضغطة المدير على زر الموافقة أو الرفض"""
    query = update.callback_query
    await query.answer()

    action, approval_id = query.data.split(":", 1)
    job = PENDING_APPROVALS.pop(approval_id, None)

    if not job:
        await query.edit_message_text("⚠️ This request has expired or was already handled.")
        return

    if action == "reject":
        save_order(job["order_id"], job["units"], job["deadline"], job["machine_id"], "rejected", approval_id)
        await query.edit_message_text(f"❌ Plan Rejected ({approval_id}). No machines were started.")
        return

    if action == "approve":
        save_order(job["order_id"], job["units"], job["deadline"], job["machine_id"], "approved", approval_id)
        try:
            requests.post(f"{FACTORY_URL}/approve/{approval_id}", timeout=5).raise_for_status()
            requests.post(
                f"{FACTORY_URL}/machines/{job['machine_id']}/start",
                json={
                    "approval_id": approval_id,
                    "order_id": job["order_id"],
                    "units": job["units"],
                },
                timeout=5,
            ).raise_for_status()

            await query.edit_message_text(
                f"✅ Approved & Started!\n"
                f"Order: {job['order_id']} | Machine: {job['machine_id']} | Approval: {approval_id}"
            )
        except requests.exceptions.RequestException:
            await query.edit_message_text(
                f"✅ Approved & Saved ({job['order_id']}).\n"
                "⚠️ Factory controller is offline, so the start command was not sent."
            )


def main():
    if not TOKEN:
        raise ValueError("Missing TELEGRAM_BOT_TOKEN in .env")

    init_db()
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(handle_decision))

    print("Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()