"""
Facebook Messenger FAQ Bot - Main Flask Application
"""
import os
import hmac
import hashlib
import logging
from flask import Flask, request, jsonify
import requests

from config import Config
from matcher import FAQMatcher

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Initialize Flask app
app = Flask(__name__)

# Initialize FAQ matcher
try:
    matcher = FAQMatcher(
        faq_file_path='faq_data.json',
        threshold=Config.MATCH_THRESHOLD
    )
    logger.info(f"FAQ Matcher initialized with {len(matcher.faqs)} FAQs")
except Exception as e:
    logger.error(f"Error initializing FAQ matcher: {e}")
    matcher = None


def verify_webhook_signature(payload: bytes, signature: str) -> bool:
    """
    Verify that the webhook request came from Facebook
    
    Args:
        payload: Raw request body
        signature: X-Hub-Signature-256 header value
        
    Returns:
        True if signature is valid, False otherwise
    """
    if not Config.APP_SECRET:
        logger.warning("APP_SECRET not configured, skipping signature verification")
        return True
    
    if not signature:
        logger.warning("No signature provided in request")
        return False
    
    try:
        # Facebook sends signature as "sha256=<signature>"
        if not signature.startswith('sha256='):
            logger.warning("Invalid signature format")
            return False
        
        signature = signature.replace('sha256=', '')
        
        # Calculate expected signature
        expected_signature = hmac.new(
            Config.APP_SECRET.encode('utf-8'),
            payload,
            hashlib.sha256
        ).hexdigest()
        
        # Compare signatures
        return hmac.compare_digest(expected_signature, signature)
    except Exception as e:
        logger.error(f"Error verifying signature: {e}")
        return False


def send_message(recipient_id: str, message_text: str) -> bool:
    """
    Send a text message to a Facebook user
    
    Args:
        recipient_id: Facebook user ID (PSID)
        message_text: Message text to send
        
    Returns:
        True if message sent successfully, False otherwise
    """
    if not Config.FACEBOOK_PAGE_ACCESS_TOKEN:
        logger.error("FACEBOOK_PAGE_ACCESS_TOKEN not configured")
        return False
    
    url = f"https://graph.facebook.com/v18.0/me/messages"
    
    headers = {
        "Content-Type": "application/json"
    }
    
    params = {
        "access_token": Config.FACEBOOK_PAGE_ACCESS_TOKEN
    }
    
    # Split long messages into chunks (Facebook has a 2000 character limit)
    max_length = 2000
    messages = []
    
    if len(message_text) <= max_length:
        messages = [message_text]
    else:
        # Split by newlines first, then by length
        lines = message_text.split('\n')
        current_chunk = ""
        
        for line in lines:
            if len(current_chunk) + len(line) + 1 <= max_length:
                current_chunk += line + '\n'
            else:
                if current_chunk:
                    messages.append(current_chunk.strip())
                current_chunk = line + '\n'
        
        if current_chunk:
            messages.append(current_chunk.strip())
    
    # Send each message chunk
    success = True
    for msg in messages:
        data = {
            "recipient": {"id": recipient_id},
            "message": {"text": msg}
        }
        
        try:
            response = requests.post(url, headers=headers, params=params, json=data, timeout=10)
            response.raise_for_status()
            logger.info(f"Message sent successfully to {recipient_id}")
        except requests.exceptions.RequestException as e:
            logger.error(f"Error sending message: {e}")
            if hasattr(e, 'response') and e.response is not None:
                logger.error(f"Response: {e.response.text}")
            success = False
    
    return success


def handle_message(sender_id: str, message_text: str):
    """
    Process incoming message and send response
    
    Args:
        sender_id: Facebook user ID (PSID)
        message_text: Text of the message
    """
    logger.info(f"Received message from {sender_id}: {message_text}")
    
    if not matcher:
        response = "Sorry, the FAQ system is currently unavailable. Please try again later."
        send_message(sender_id, response)
        return
    
    # Get answer from matcher
    try:
        answer = matcher.get_answer(message_text)
        send_message(sender_id, answer)
    except Exception as e:
        logger.error(f"Error processing message: {e}")
        error_response = "Sorry, I encountered an error processing your request. Please try again."
        send_message(sender_id, error_response)


@app.route('/', methods=['GET'])
def home():
    """Health check endpoint"""
    return jsonify({
        "status": "ok",
        "message": "Facebook FAQ Bot is running",
        "faqs_loaded": len(matcher.faqs) if matcher else 0
    })


@app.route('/webhook', methods=['GET'])
def verify_webhook():
    """
    Facebook webhook verification endpoint
    Facebook will send a GET request with verification parameters
    """
    # Get parameters from request
    mode = request.args.get('hub.mode')
    token = request.args.get('hub.verify_token')
    challenge = request.args.get('hub.challenge')
    
    logger.info(f"Webhook verification request - mode: {mode}, token provided: {token is not None}")
    
    # Check if mode and token are present
    if mode and token:
        # Check if mode and token are correct
        if mode == 'subscribe' and token == Config.FACEBOOK_VERIFY_TOKEN:
            logger.info("Webhook verified successfully")
            # Return challenge to verify webhook
            return challenge, 200
        else:
            logger.warning("Webhook verification failed - invalid token")
            return "Forbidden", 403
    
    logger.warning("Webhook verification failed - missing parameters")
    return "Bad Request", 400


@app.route('/webhook', methods=['POST'])
def webhook():
    """
    Facebook webhook endpoint for receiving messages
    """
    # Get request body and signature
    body = request.get_data()
    signature = request.headers.get('X-Hub-Signature-256', '')
    
    # Verify signature
    if not verify_webhook_signature(body, signature):
        logger.warning("Invalid webhook signature")
        return "Forbidden", 403
    
    # Parse JSON body
    try:
        data = request.get_json()
    except Exception as e:
        logger.error(f"Error parsing JSON: {e}")
        return "Bad Request", 400
    
    # Process webhook event
    if data.get('object') == 'page':
        for entry in data.get('entry', []):
            for messaging_event in entry.get('messaging', []):
                sender_id = messaging_event.get('sender', {}).get('id')
                
                # Handle message event
                if messaging_event.get('message'):
                    message = messaging_event['message']
                    
                    # Only process text messages (ignore images, stickers, etc.)
                    if message.get('text'):
                        message_text = message['text']
                        handle_message(sender_id, message_text)
                
                # Handle postback event (for Get Started button, etc.)
                elif messaging_event.get('postback'):
                    postback = messaging_event['postback']
                    payload = postback.get('payload', '')
                    
                    # Send welcome message for Get Started button
                    if payload == 'GET_STARTED':
                        welcome_msg = (
                            "👋 Welcome! I'm your FAQ assistant.\n\n"
                            "Ask me anything about:\n"
                            "• Shipping & Delivery\n"
                            "• Payments & Pricing\n"
                            "• Returns & Refunds\n"
                            "• Products & Warranty\n"
                            "• Orders & Tracking\n"
                            "• Account & Support\n\n"
                            "Just type your question and I'll help you find the answer!"
                        )
                        send_message(sender_id, welcome_msg)
    
    # Return 200 OK to acknowledge receipt
    return "OK", 200


@app.route('/health', methods=['GET'])
def health_check():
    """Health check endpoint for monitoring"""
    status = {
        "status": "healthy",
        "matcher_initialized": matcher is not None,
        "faqs_count": len(matcher.faqs) if matcher else 0,
        "config_valid": False
    }
    
    try:
        Config.validate()
        status["config_valid"] = True
    except ValueError as e:
        status["config_error"] = str(e)
    
    return jsonify(status), 200


@app.errorhandler(404)
def not_found(error):
    """Handle 404 errors"""
    return jsonify({"error": "Not found"}), 404


@app.errorhandler(500)
def internal_error(error):
    """Handle 500 errors"""
    logger.error(f"Internal error: {error}")
    return jsonify({"error": "Internal server error"}), 500


if __name__ == '__main__':
    # Validate configuration
    try:
        Config.validate()
        logger.info("Configuration validated successfully")
    except ValueError as e:
        logger.warning(f"Configuration validation failed: {e}")
        logger.warning("Some features may not work properly")
    
    # Run the app
    logger.info(f"Starting Flask app on {Config.HOST}:{Config.PORT}")
    app.run(
        host=Config.HOST,
        port=Config.PORT,
        debug=Config.DEBUG
    )
