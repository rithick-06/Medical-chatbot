# app/webhooks.py
from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import Response
from app.config import TWILIO_AUTH_TOKEN
from twilio.request_validator import RequestValidator
from twilio.twiml.messaging_response import MessagingResponse
from app.langchain_rag import answer_query
from app.db import SessionLocal, OptIn, init_db
from datetime import datetime
import urllib.parse

app = FastAPI()

def validate_twilio_request(request: Request, form_dict: dict):
    signature = request.headers.get("x-twilio-signature", "") or request.headers.get("X-Twilio-Signature", "")
    if not TWILIO_AUTH_TOKEN:
        # Can't validate but proceed (not recommended for prod)
        return True
    validator = RequestValidator(TWILIO_AUTH_TOKEN)
    # full URL Twilio used (public URL configured in Twilio console)
    url = str(request.url)
    # form_dict should be a dict of strings
    return validator.validate(url, form_dict, signature)

@app.post("/twilio/webhook")
async def twilio_webhook(request: Request):
    form = await request.form()
    form_dict = dict(form)
    # Validate signature
    if not validate_twilio_request(request, form_dict):
        raise HTTPException(status_code=403, detail="Twilio signature validation failed")

    from_number = form_dict.get("From")
    body = form_dict.get("Body", "").strip()
    # Normalize number for storage
    phone_key = from_number

    init_db()
    session = SessionLocal()
    # handle opt-out commands
    if body.lower() in ("stop", "unsubscribe", "optout", "opt-out"):
        # find or create record
        rec = session.query(OptIn).filter(OptIn.phone == phone_key).first()
        if rec:
            rec.opted_in = False
        else:
            rec = OptIn(phone=phone_key, channel="whatsapp" if phone_key.startswith("whatsapp:") else "sms", opted_in=False)
            session.add(rec)
        session.commit()
        resp = MessagingResponse()
        resp.message("You have been unsubscribed from outbreak alerts. To opt-in again reply START.")
        session.close()
        return Response(content=str(resp), media_type="application/xml")

    if body.lower() in ("start", "subscribe", "optin", "opt-in"):
        rec = session.query(OptIn).filter(OptIn.phone == phone_key).first()
        if rec:
            rec.opted_in = True
        else:
            rec = OptIn(phone=phone_key, channel="whatsapp" if phone_key.startswith("whatsapp:") else "sms", opted_in=True)
            session.add(rec)
        session.commit()
        session.close()
        resp = MessagingResponse()
        resp.message("Thanks — you're now subscribed to outbreak alerts.")
        return Response(content=str(resp), media_type="application/xml")

    # For any other message: treat as a RAG query
    try:
        answer = answer_query(body)
    except Exception as e:
        answer = "Sorry, something went wrong while processing your question."

    # Save opt-in record if not present (implicit opt-in via message)
    rec = session.query(OptIn).filter(OptIn.phone == phone_key).first()
    if not rec:
        rec = OptIn(phone=phone_key, channel="whatsapp" if phone_key.startswith("whatsapp:") else "sms", opted_in=True)
        session.add(rec)
        session.commit()
    session.close()

    # Return TwiML response for immediate reply
    resp = MessagingResponse()
    # Ensure message not too long for SMS (you may want to chunk)
    resp.message(answer)
    return Response(content=str(resp), media_type="application/xml")


# Voice / IVR endpoint
from twilio.twiml.voice_response import VoiceResponse, Gather

@app.post("/twilio/voice")
async def twilio_voice(request: Request):
    form = await request.form()
    form_dict = dict(form)
    if not validate_twilio_request(request, form_dict):
        raise HTTPException(status_code=403, detail="Twilio signature validation failed")
    resp = VoiceResponse()
    gather = Gather(num_digits=1, action="/twilio/voice/gather", method="POST")
    gather.say("Welcome to the Health Info line. Press 1 for current alerts. Press 2 to receive safety tips via SMS. Press 3 to speak to an operator.")
    resp.append(gather)
    resp.say("We didn't receive input. Goodbye.")
    return Response(content=str(resp), media_type="application/xml")

@app.post("/twilio/voice/gather")
async def twilio_voice_gather(request: Request):
    form = await request.form()
    digit = form.get("Digits")
    resp = VoiceResponse()
    if digit == "1":
        resp.say("Current alerts: Please check your WhatsApp or SMS for region-specific alerts.")
    elif digit == "2":
        # Collect an entered phone number (digits) from caller
        gather2 = Gather(num_digits=12, action="/twilio/voice/save_number", method="POST", timeout=10)
        gather2.say("Please enter your phone number including country code, then press the pound key.")
        resp.append(gather2)

    elif digit == "3":
        resp.say("Transferring to an operator. Please hold.")
        # You might forward to a human operator number here
        resp.dial("+1999XXXXXXX")
    else:
        resp.say("Invalid input. Goodbye.")
    return Response(content=str(resp), media_type="application/xml")
# --- GET endpoint for SMS/WhatsApp queries ---
@app.get("/twilio/webhook")
async def twilio_webhook_get(From: str = "", Body: str = ""):
    # For GET, parameters come as query params
    from_number = From
    body = Body.strip()

    # Normalize number
    phone_key = from_number

    init_db()
    session = SessionLocal()

    # Handle opt-out commands
    if body.lower() in ("stop", "unsubscribe", "optout", "opt-out"):
        rec = session.query(OptIn).filter(OptIn.phone == phone_key).first()
        if rec:
            rec.opted_in = False
        else:
            rec = OptIn(phone=phone_key, channel="whatsapp" if phone_key.startswith("whatsapp:") else "sms", opted_in=False)
            session.add(rec)
        session.commit()
        resp = MessagingResponse()
        resp.message("You have been unsubscribed from outbreak alerts. To opt-in again reply START.")
        session.close()
        return Response(content=str(resp), media_type="application/xml")

    if body.lower() in ("start", "subscribe", "optin", "opt-in"):
        rec = session.query(OptIn).filter(OptIn.phone == phone_key).first()
        if rec:
            rec.opted_in = True
        else:
            rec = OptIn(phone=phone_key, channel="whatsapp" if phone_key.startswith("whatsapp:") else "sms", opted_in=True)
            session.add(rec)
        session.commit()
        session.close()
        resp = MessagingResponse()
        resp.message("Thanks — you're now subscribed to outbreak alerts.")
        return Response(content=str(resp), media_type="application/xml")

    # For any other message: treat as a RAG query
    try:
        answer = answer_query(body)
    except Exception:
        answer = "Sorry, something went wrong while processing your question."

    rec = session.query(OptIn).filter(OptIn.phone == phone_key).first()
    if not rec:
        rec = OptIn(phone=phone_key, channel="whatsapp" if phone_key.startswith("whatsapp:") else "sms", opted_in=True)
        session.add(rec)
        session.commit()
    session.close()

    resp = MessagingResponse()
    resp.message(answer)
    return Response(content=str(resp), media_type="application/xml")


# --- Optional: GET endpoint for health check ---
@app.get("/twilio/health")
async def health_check():
    return {"status": "ok", "message": "Webhook is running"}

@app.post("/rag_query")
async def rag_query_endpoint(request: Request):
    form = await request.form()
    form_dict = dict(form)
    # Validate signature
    if not validate_twilio_request(request, form_dict):  # Correctly validates the twilio request
        raise HTTPException(status_code=403, detail="Twilio signature validation failed")
    query = form_dict.get("Body")
    if not query:
        raise HTTPException(status_code=400, detail="Missing query parameter")
    try:
        answer = answer_query(query)
        return {"answer": answer}
    except Exception as e:
        print("RAG query failed:", e)
        raise HTTPException(status_code=500, detail="Failed to process query")

@app.post("/twilio/voice/save_number")
async def twilio_voice_save_number(request: Request):
    form = await request.form()
    digits = form.get("Digits") or ""
    # Simple sanitization (expect E.164 without +). Caller should include country code.
    phone = digits.strip()
    if phone and not phone.startswith("+"):
        phone = "+" + phone
    # Save as SMS opt-in
    init_db()
    session = SessionLocal()
    try:
        rec = session.query(OptIn).filter(OptIn.phone == phone).first()
        if rec:
            rec.opted_in = True
            rec.channel = "sms"
        else:
            rec = OptIn(phone=phone, channel="sms", opted_in=True)
            session.add(rec)
        session.commit()
    except Exception as e:
        print("Error saving phone from IVR:", e)
        session.rollback()
    finally:
        session.close()
    resp = VoiceResponse()
    resp.say("Thank you. We will send safety tips to that phone number.")
    return Response(content=str(resp), media_type="application/xml")
