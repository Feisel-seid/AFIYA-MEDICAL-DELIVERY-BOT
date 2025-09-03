import logging
import os
import uuid
from typing import Dict, Any, Optional, List

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ForceReply,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
)
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    ContextTypes,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
)

# ========================
# Configuration
# ========================
# Replace with your actual bot token and admin channel/group ID or @username
BOT_TOKEN = os.getenv("BOT_TOKEN", "7550613319:AAECDKLNQkmnBz9KQAkb7QZXnKOtXin1M1g")
# Prefer ADMIN_CHAT (can be "@channelusername" or "-100123..."), fallback to ADMIN_CHANNEL_ID (int)
ADMIN_CHAT_ENV = os.getenv("ADMIN_CHAT")
ADMIN_CHANNEL_ID_ENV = os.getenv("ADMIN_CHANNEL_ID", "-1002725241084")  # e.g., -1001234567890

def get_admin_chat() -> Any:
    # If ADMIN_CHAT provided, allow string usernames like @mychannel
    if ADMIN_CHAT_ENV:
        chat = ADMIN_CHAT_ENV.strip()
        # If it's a numeric string, convert to int
        if chat.lstrip("-").isdigit():
            try:
                return int(chat)
            except Exception:
                logger.warning("Invalid ADMIN_CHAT value; falling back to ADMIN_CHANNEL_ID_ENV")
        return chat  # e.g., "@mychannel"
    # Fallback to ADMIN_CHANNEL_ID (int)
    try:
        return int(ADMIN_CHANNEL_ID_ENV)
    except Exception:
        logger.error("Invalid ADMIN_CHANNEL_ID value. Please set ADMIN_CHAT or ADMIN_CHANNEL_ID correctly.")
        return ADMIN_CHANNEL_ID_ENV

# ========================
# Logging
# ========================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ========================
# In-memory storage
# ========================
# user_states holds the current step for each user and any temp data
# Example: {
#   user_id: {
#       "state": "WAITING_PRESCRIPTION" | "WAITING_PHONE" | "WAITING_LOCATION" | "WAITING_RECEIPT" | None,
#       "current_order_id": str | None,
#   }
# }
user_states: Dict[int, Dict[str, Any]] = {}

# orders holds all orders lifecycle
# Example: {
#   order_id: {
#       "user_id": int,
#       "username": str | None,
#       "prescription_file_id": str,
#       "prescription_type": "photo" | "document",
#       "phone": str,
#       "location": str,
#       "status": "submitted" | "approved" | "price_sent" | "awaiting_payment" | "receipt_sent" | "payment_confirmed" | "completed" | "rejected",
#       "price": str | None,
#       "receipt_file_id": str | None,
#       "admin_message_id": int | None,
#   }
# }
orders: Dict[str, Dict[str, Any]] = {}

# Track which admin user is currently entering price for which order
# Example: { admin_user_id: order_id }
admin_waiting_price: Dict[int, str] = {}

# Dynamic payment account settings (editable by admins)
# If None, defaults will be used
PAYMENT_ACCOUNT_TEXT: Optional[str] = None
# Multiple bank accounts support
PAYMENT_ACCOUNTS: List[str] = []
# Track which admin is setting or adding account text
admin_waiting_account: Dict[int, bool] = {}
admin_waiting_account_add: Dict[int, bool] = {}


# ========================
# Helper functions
# ========================

def get_user_state(user_id: int) -> Dict[str, Any]:
    if user_id not in user_states:
        user_states[user_id] = {"state": None, "current_order_id": None}
    return user_states[user_id]


def set_user_state(user_id: int, state: Optional[str], current_order_id: Optional[str] = None) -> None:
    user_states[user_id] = {"state": state, "current_order_id": current_order_id}


def order_summary_text(order_id: str) -> str:
    o = orders[order_id]
    user_mention = f"@{o.get('username')}" if o.get("username") else f"User {o['user_id']}"
    lines = [
        f"🧾 <b>New Order</b> #{order_id[:8]}",
        f"• Customer: {user_mention} (ID: {o['user_id']})",
        f"• Phone: {o.get('phone', '-')}",
        f"• Location: {o.get('location', '-')}",
    ]
    if o.get("price"):
        lines.append(f"• Price: {o['price']}")
    if o.get("status"):
        lines.append(f"• Status: {o['status']}")
    return "\n".join(lines)


async def send_admin_order(update_or_context: Any, context: ContextTypes.DEFAULT_TYPE, order_id: str) -> None:
    o = orders[order_id]
    # Prepare inline buttons for admin: Approve / Reject
    keyboard = [
        [
            InlineKeyboardButton(text="✅ Approve", callback_data=f"approve:{order_id}"),
            InlineKeyboardButton(text="❌ Reject", callback_data=f"reject:{order_id}"),
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    caption = order_summary_text(order_id)

    try:
        # Copy the user's prescription message to admin channel, then reply with summary + buttons
        if o["prescription_type"] == "photo":
            await context.bot.send_photo(
                chat_id=get_admin_chat(),
                photo=o["prescription_file_id"],
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
        else:
            await context.bot.send_document(
                chat_id=get_admin_chat(),
                document=o["prescription_file_id"],
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
    except Exception as e:
        logger.exception("Failed to send order to admin channel: %s", e)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Step 1: Ask for prescription
    user = update.effective_user
    set_user_state(user.id, "WAITING_PRESCRIPTION")
    await update.message.reply_text(
        "👋 Welcome! Please upload your prescription as a photo or document.",
        reply_markup=ReplyKeyboardRemove(),
    )


async def handle_prescription(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message: Message = update.message
    state = get_user_state(user.id)

    if state.get("state") != "WAITING_PRESCRIPTION":
        return  # Ignore if not expected

    # Determine whether we received a photo or a document
    file_id = None
    prescription_type = None

    if message.photo:
        # Choose the highest resolution photo
        photo = message.photo[-1]
        file_id = photo.file_id
        prescription_type = "photo"
    elif message.document:
        file_id = message.document.file_id
        prescription_type = "document"

    if not file_id:
        await message.reply_text("Please send a valid photo or document of your prescription.")
        return

    # Create an order
    order_id = uuid.uuid4().hex
    orders[order_id] = {
        "user_id": user.id,
        "username": user.username,
        "prescription_file_id": file_id,
        "prescription_type": prescription_type,
        "phone": None,
        "location": None,
        "status": "submitted",
        "price": None,
        "receipt_file_id": None,
        "admin_message_id": None,
    }

    # Update state to ask for phone number
    set_user_state(user.id, "WAITING_PHONE", current_order_id=order_id)
    await message.reply_text("📞 Please enter your phone number (e.g., +1 555 123 4567).")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message: Message = update.message
    text = message.text.strip() if message.text else ""

    # Reply keyboard buttons (customer menu)
    if text in {"My Orders", "🆘 Help", "Help", "💬 Feedback", "Feedback"}:
        if text in {"My Orders"}:
            await show_user_orders(user_id=user.id, context=context)
            return
        if text in {"🆘 Help", "Help"}:
            await context.bot.send_message(chat_id=user.id, text="Help: Upload prescription, enter phone and location. Use Confirm & Pay to proceed, then upload receipt.")
            return
        if text in {"💬 Feedback", "Feedback"}:
            set_user_state(user.id, "WAITING_FEEDBACK")
            await context.bot.send_message(chat_id=user.id, text="Please type your feedback and send it here.")
            return

    # Customer feedback text?
    state = get_user_state(user.id)
    if state.get("state") == "WAITING_FEEDBACK":
        if not text:
            await message.reply_text("Please type your feedback message.")
            return
        # Forward to admin
        try:
            user_mention = f"@{user.username}" if user.username else f"User {user.id}"
            await context.bot.send_message(
                chat_id=get_admin_chat(),
                text=f"🗣️ Feedback from {user_mention} (ID: {user.id}):\n\n{text}",
            )
        except Exception:
            logger.exception("Failed to forward feedback to admin")
        await message.reply_text("✅ Thanks for your feedback!")
        set_user_state(user.id, None, None)
        return

    # Admin entering or updating payment account?
    if user.id in admin_waiting_account:
        if not text:
            await message.reply_text("Please send the account details text.")
            return
        PAYMENT_ACCOUNT_TEXT_PTR = text
        # Assign to global
        globals()["PAYMENT_ACCOUNT_TEXT"] = PAYMENT_ACCOUNT_TEXT_PTR
        admin_waiting_account.pop(user.id, None)
        # Acknowledge to admin and announce to admin chat
        try:
            await context.bot.send_message(chat_id=user.id, text="✅ Payment account updated.")
        except Exception:
            pass
        try:
            await context.bot.send_message(chat_id=get_admin_chat(), text="🔄 Payment account was updated by an admin.")
        except Exception:
            pass
        return

    # Admin adding a new account line to the list
    if user.id in admin_waiting_account_add:
        if not text:
            await message.reply_text("Please send the account line text.")
            return
        PAYMENT_ACCOUNTS.append(text)
        admin_waiting_account_add.pop(user.id, None)
        try:
            await context.bot.send_message(chat_id=user.id, text="✅ Bank account added.")
        except Exception:
            pass
        try:
            await context.bot.send_message(chat_id=get_admin_chat(), text="➕ A bank account was added.")
        except Exception:
            pass
        return

    # Admin entering price?
    if user.id in admin_waiting_price:
        order_id = admin_waiting_price.pop(user.id)
        if order_id in orders and orders[order_id]["status"] in {"approved", "awaiting_payment"}:
            if not text:
                await (update.effective_message.reply_text("Please send a valid price.") if update.effective_message else context.bot.send_message(chat_id=user.id, text="Please send a valid price."))
                return

            orders[order_id]["price"] = text
            orders[order_id]["status"] = "price_sent"

            # Notify customer with Confirm & Pay button
            keyboard = [[InlineKeyboardButton("💳 Confirm & Pay", callback_data=f"confirm_pay:{order_id}")]]
            try:
                await context.bot.send_message(
                    chat_id=orders[order_id]["user_id"],
                    text=f"✅ Your order is approved. Total price: {text}. Please confirm and pay.",
                    reply_markup=InlineKeyboardMarkup(keyboard),
                )
            except Exception as e:
                logger.exception("Failed to notify customer of price: %s", e)

            # Update admin channel with price info
            try:
                await context.bot.send_message(
                    chat_id=get_admin_chat(),
                    text=f"💰 Price set for order #{order_id[:8]}: {text}",
                )
            except Exception:
                logger.exception("Failed to send price info to admin channel")

            # Acknowledge to admin
            try:
                await context.bot.send_message(chat_id=user.id, text=f"Price sent to customer for order #{order_id[:8]}.")
            except Exception:
                pass
            return

    # Handle customer states
    current_state = state.get("state")
    order_id = state.get("current_order_id")

    if current_state == "WAITING_PHONE":
        if not text:
            await message.reply_text("Please enter a valid phone number as text.")
            return
        if not order_id or order_id not in orders:
            await message.reply_text("Order not found. Please send /start to begin again.")
            set_user_state(user.id, None, None)
            return
        orders[order_id]["phone"] = text
        set_user_state(user.id, "WAITING_LOCATION", current_order_id=order_id)
        await message.reply_text("📍 Please enter your location (city and country). Example: Paris, France")
        return

    if current_state == "WAITING_LOCATION":
        if not text:
            await message.reply_text("Please enter your location as text, e.g., City, Country.")
            return
        if not order_id or order_id not in orders:
            await message.reply_text("Order not found. Please send /start to begin again.")
            set_user_state(user.id, None, None)
            return
        orders[order_id]["location"] = text
        orders[order_id]["status"] = "submitted"

        await message.reply_text("✅ Thank you! Your order has been submitted and is awaiting review.")

        # Send to admin channel
        await send_admin_order(update, context, order_id)

        # Clear state for now
        set_user_state(user.id, None, None)
        return

    # If user is in WAITING_RECEIPT, text is not expected
    if current_state == "WAITING_RECEIPT":
        await message.reply_text("Please upload the payment receipt as a photo or document.")
        return

    # Fallback: ignore or instruct
    if update.message and update.message.text:
        await update.message.reply_text("Please use /start to place a new order.")


async def handle_receipt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message: Message = update.message
    state = get_user_state(user.id)

    if state.get("state") != "WAITING_RECEIPT":
        return

    order_id = state.get("current_order_id")
    if not order_id or order_id not in orders:
        await message.reply_text("Order not found. Please use /start to begin again.")
        set_user_state(user.id, None, None)
        return

    file_id = None
    if message.photo:
        file_id = message.photo[-1].file_id
    elif message.document:
        file_id = message.document.file_id

    if not file_id:
        await message.reply_text("Please send a valid photo or document as receipt.")
        return

    # Save receipt
    orders[order_id]["receipt_file_id"] = file_id
    orders[order_id]["status"] = "receipt_sent"

    await message.reply_text("✅ Receipt received. We'll confirm shortly.")

    # Forward to admin channel with Confirm Payment button
    keyboard = [[InlineKeyboardButton("✅ Confirm Payment", callback_data=f"confirm_payment:{order_id}")]]
    caption = f"🧾 <b>Payment Receipt</b> for order #{order_id[:8]}\nCustomer ID: {orders[order_id]['user_id']}"

    try:
        if message.photo:
            await context.bot.send_photo(
                chat_id=get_admin_chat(),
                photo=file_id,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
        else:
            await context.bot.send_document(
                chat_id=get_admin_chat(),
                document=file_id,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
    except Exception:
        logger.exception("Failed to forward receipt to admin channel")

    # Clear state
    set_user_state(user.id, None, None)


# Unified media handler to avoid filter conflicts between prescription and receipt uploads
async def handle_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    state = get_user_state(user.id)
    current_state = state.get("state")

    # Route based on user's current state
    if current_state == "WAITING_PRESCRIPTION":
        await handle_prescription(update, context)
        return
    if current_state == "WAITING_RECEIPT":
        await handle_receipt(update, context)
        return
    # Ignore media when not expected
    return


# ========================
# Callback queries (inline buttons)
# ========================
async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return

    await query.answer()

    data = query.data or ""
    user = update.effective_user

    # Support callbacks with and without order_id
    if ":" in data:
        action, order_id = data.split(":", 1)
    else:
        action, order_id = data, None

    if order_id and order_id not in orders and action not in {"menu_my_orders", "menu_help", "menu_feedback", "acct_set", "acct_show", "acct_delete"}:
        await (query.edit_message_caption(caption="❗ Order not found or expired.") if query.message and query.message.caption else query.edit_message_text("❗ Order not found or expired."))
        return

    # Customer menu actions
    if action == "menu_my_orders":
        await show_user_orders(user_id=user.id, context=context)
        return
    if action == "menu_help":
        await context.bot.send_message(chat_id=user.id, text="Help: Upload prescription, enter phone and location. Use Confirm & Pay to proceed, then upload receipt.")
        return
    if action == "menu_feedback":
        set_user_state(user.id, "WAITING_FEEDBACK")
        await context.bot.send_message(chat_id=user.id, text="Please type your feedback and send it here.")
        return

    # Admin actions: approve or reject
    if action == "approve":
        orders[order_id]["status"] = "approved"
        # Ask admin to enter the total price as a reply in any chat
        admin_waiting_price[user.id] = order_id
        dm_text = (
            f"✅ Order #{order_id[:8]} approved.\n"
            f"Please reply with the total price (e.g., 49.99 USD)."
        )
        # Prefer DM to ensure we can identify the admin user reliably
        try:
            await context.bot.send_message(
                chat_id=user.id,
                text=dm_text,
                reply_markup=ForceReply(selective=True, input_field_placeholder="49.99 USD"),
            )
            # Let channel know a DM was sent
            await query.message.reply_text("I sent you a DM. Please reply there with the total price.")
        except Exception as e:
            logger.warning("Failed to DM admin for price; falling back to channel prompt: %s", e)
            fallback_text = (
                f"✅ Order #{order_id[:8]} approved.\n"
                f"Please enter the total price here as a message (e.g., 49.99 USD)."
            )
            await query.message.reply_text(fallback_text)
        return

    if action == "reject":
        orders[order_id]["status"] = "rejected"
        # Inform user
        try:
            await context.bot.send_message(
                chat_id=orders[order_id]["user_id"],
                text="❌ Your order was rejected. Please contact support if you have questions.",
            )
        except Exception:
            logger.exception("Failed to notify user about rejection")
        # Update admin message
        if query.message:
            if query.message.caption:
                await query.edit_message_caption(
                    caption=order_summary_text(order_id) + "\n\n❌ Rejected",
                    parse_mode=ParseMode.HTML,
                )
            else:
                await query.edit_message_text(order_summary_text(order_id) + "\n\n❌ Rejected", parse_mode=ParseMode.HTML)
        return

    # Customer action: confirm & pay
    if action == "confirm_pay":
        orders[order_id]["status"] = "awaiting_payment"
        customer_id = orders[order_id]["user_id"]
        set_user_state(customer_id, "WAITING_RECEIPT", current_order_id=order_id)
        # Send account info and ask for receipt upload
        account_intro = "💳 Payment details\n"
        # Compose multiple accounts if provided; else fall back to single text or default
        if PAYMENT_ACCOUNTS:
            dynamic_text = "\n".join(f"• {line}" for line in PAYMENT_ACCOUNTS)
        else:
            dynamic_text = PAYMENT_ACCOUNT_TEXT if PAYMENT_ACCOUNT_TEXT else "Account: 1000289213019\nBank: CBE"
        account_message = f"{account_intro}{dynamic_text}\n\nAfter payment, please upload your payment receipt (photo or screenshot)."
        await context.bot.send_message(chat_id=customer_id, text=account_message)
        # Update admin channel
        try:
            await context.bot.send_message(
                chat_id=get_admin_chat(),
                text=f"⏳ Awaiting payment receipt for order #{order_id[:8]}",
            )
        except Exception:
            logger.exception("Failed to inform admin about payment awaiting")
        return

    # Admin settings panel callbacks
    if action == "acct_set":
        admin_waiting_account[user.id] = True
        await context.bot.send_message(
            chat_id=user.id,
            text=(
                "Please send the payment account details as text.\n"
                "Example:\nAccount: 12345\nBank: CBE"
            ),
        )
        await query.message.reply_text("I sent you a DM. Reply there with the new account details.")
        return

    if action == "acct_show":
        text = PAYMENT_ACCOUNT_TEXT if PAYMENT_ACCOUNT_TEXT else "Not set. Using default.\nAccount: 1000289213019\nBank: CBE"
        await query.message.reply_text(f"Current payment account:\n\n{text}")
        return

    if action == "acct_delete":
        globals()["PAYMENT_ACCOUNT_TEXT"] = None
        await query.message.reply_text("Payment account cleared. Now using default account.")
        return

    if action == "acct_add":
        admin_waiting_account_add[user.id] = True
        await context.bot.send_message(
            chat_id=user.id,
            text=(
                "Send a bank account line to add.\n"
                "Example: Account: 12345 — Bank: CBE"
            ),
        )
        await query.message.reply_text("I sent you a DM. Reply there with the bank line to add.")
        return

    if action == "acct_list":
        if PAYMENT_ACCOUNTS:
            text = "\n".join(f"• {line}" for line in PAYMENT_ACCOUNTS)
        else:
            text = "No banks added. Using the single account text or default."
        await query.message.reply_text(f"Banks on file:\n\n{text}")
        return

    if action == "acct_clear":
        PAYMENT_ACCOUNTS.clear()
        await query.message.reply_text("All banks cleared. Customer will see the single account text or default.")
        return

    # Admin confirms payment
    if action == "confirm_payment":
        orders[order_id]["status"] = "payment_confirmed"
        customer_id = orders[order_id]["user_id"]
        # Notify customer with Done button
        keyboard = [[InlineKeyboardButton("✅ Done", callback_data=f"done:{order_id}")]]
        await context.bot.send_message(
            chat_id=customer_id,
            text="✅ Payment confirmed. Your order is on the way 🚚. Click Done after delivery.",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        # Update admin channel message
        if query.message:
            if query.message.caption:
                await query.edit_message_caption(
                    caption=query.message.caption + "\n\n✅ Payment confirmed",
                    parse_mode=ParseMode.HTML,
                )
            else:
                await query.edit_message_text((query.message.text or "") + "\n\n✅ Payment confirmed")
        return

    # Customer marks done
    if action == "done":
        orders[order_id]["status"] = "completed"
        customer_id = orders[order_id]["user_id"]
        await context.bot.send_message(chat_id=customer_id, text="🎉 Order completed. Thank you!")
        # Inform admin channel
        try:
            await context.bot.send_message(
                chat_id=get_admin_chat(),
                text=f"🎉 Order #{order_id[:8]} marked as completed by the customer.",
            )
        except Exception:
            logger.exception("Failed to inform admin about completion")
        if query.message:
            if query.message.caption:
                await query.edit_message_caption(
                    caption=query.message.caption + "\n\n🎉 Completed",
                    parse_mode=ParseMode.HTML,
                )
            else:
                await query.edit_message_text((query.message.text or "") + "\n\n🎉 Completed")
        return


# ========================
# Fallback / help
# ========================
async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("Use /start to place an order. Upload prescription, provide phone and location.")


async def show_customer_menu(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Legacy inline menu no longer used; keep for compatibility
    keyboard = [[InlineKeyboardButton("📦 My Orders", callback_data="menu_my_orders"), InlineKeyboardButton("🆘 Help", callback_data="menu_help")], [InlineKeyboardButton("💬 Feedback", callback_data="menu_feedback")]]
    await context.bot.send_message(chat_id=chat_id, text="Choose an option:", reply_markup=InlineKeyboardMarkup(keyboard))


async def customer_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Show persistent reply keyboard
    keyboard = [
        [KeyboardButton("My Orders"), KeyboardButton("🆘 Help")],
        [KeyboardButton("💬 Feedback")],
    ]
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text="Choose an option:",
        reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=False),
    )


async def show_user_orders(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Group orders for this user
    pending_statuses = {"submitted", "approved", "price_sent", "awaiting_payment", "receipt_sent", "payment_confirmed"}
    delivered_statuses = {"completed"}
    rejected_statuses = {"rejected"}

    user_orders = [ (oid, o) for oid, o in orders.items() if o.get("user_id") == user_id ]
    if not user_orders:
        await context.bot.send_message(chat_id=user_id, text="You have no orders yet.")
        return

    pending, delivered, rejected = [], [], []
    for oid, o in sorted(user_orders, key=lambda x: x[0], reverse=True):
        status = o.get("status")
        short = oid[:8]
        if status in pending_statuses:
            pending.append(f"• #{short} — {status}")
        elif status in delivered_statuses:
            delivered.append(f"• #{short} — {status}")
        elif status in rejected_statuses:
            rejected.append(f"• #{short} — {status}")
        else:
            pending.append(f"• #{short} — {status}")

    lines = ["📦 Your Orders:"]
    if pending:
        lines.append("\n⏳ Pending:")
        lines.extend(pending[:15])
    if delivered:
        lines.append("\n✅ Delivered:")
        lines.extend(delivered[:15])
    if rejected:
        lines.append("\n❌ Rejected:")
        lines.extend(rejected[:15])

    await context.bot.send_message(chat_id=user_id, text="\n".join(lines))


# ========================
# Main entry
# ========================
async def post_init(app):
    # Simple sanity check logs
    logger.info("Bot started. Admin chat: %s", get_admin_chat())


async def admin_test(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        msg = await context.bot.send_message(chat_id=get_admin_chat(), text="🔔 Admin test message from bot.")
        await update.message.reply_text("Sent test message to admin chat.")
    except Exception as e:
        logger.exception("Admin test failed: %s", e)
        await update.message.reply_text(f"Failed to send to admin chat: {e}")


async def payment_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Show admin settings panel in admin chat
    keyboard = [
        [
            InlineKeyboardButton(text="✏️ Set Account", callback_data="acct_set"),
            InlineKeyboardButton(text="🧾 Show", callback_data="acct_show"),
            InlineKeyboardButton(text="🗑️ Delete", callback_data="acct_delete"),
        ],
        [
            InlineKeyboardButton(text="➕ Add Bank", callback_data="acct_add"),
            InlineKeyboardButton(text="📃 List Banks", callback_data="acct_list"),
            InlineKeyboardButton(text="🧹 Clear Banks", callback_data="acct_clear"),
        ]
    ]
    try:
        await context.bot.send_message(
            chat_id=get_admin_chat(),
            text="Payment settings:",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        await update.message.reply_text("Opened payment settings in admin chat.")
    except Exception as e:
        logger.exception("Failed to open payment settings: %s", e)
        await update.message.reply_text("Failed to open payment settings in admin chat.")


def main() -> None:
    application = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).build()

    # Commands
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(CommandHandler("admin_test", admin_test))
    application.add_handler(CommandHandler("payment_settings", payment_settings))
    application.add_handler(CommandHandler("menu", customer_menu))

    # Unified media handler for both prescription and receipt uploads
    application.add_handler(MessageHandler((filters.PHOTO | filters.Document.ALL), handle_media))

    # Text messages: phone, location, or admin price
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    # Callback queries
    application.add_handler(CallbackQueryHandler(callbacks))

    application.run_polling(close_loop=False)


if __name__ == "__main__":
    main() 