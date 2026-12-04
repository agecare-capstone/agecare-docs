"""Dominios cerrados del modelo (enumeraciones de la sección 2.6 y de cada endpoint).
Se aplican como restricciones CHECK en la base."""

ROLES = ("family", "caregiver", "doctor", "elder")
SEX = ("female", "male", "other")
PLATFORMS = ("ios", "android")
LOCALES = ("es", "en")
VITAL_TYPES = (
    "heart_rate", "spo2", "sleep", "steps", "sedentary_min", "fall_event", "blood_pressure", "temperature", "glucose",
)
VITAL_SOURCES = ("wearable", "manual")
# Unidad de cada vital; se guarda con cada lectura (vital_readings.unit, DAC05-179).
VITAL_UNITS = {
    "heart_rate": "bpm", "spo2": "%", "sleep": "h", "steps": "pasos", "sedentary_min": "min",
    "fall_event": "eventos", "blood_pressure": "mmHg", "temperature": "°C", "glucose": "mg/dL",
}
DOSE_STATUS = ("pending", "taken", "postponed", "missed")
ALERT_TYPES = ("fall", "vital_out_of_range", "missed_dose", "sos", "wearable_offline", "no_intake")
MEAL_TYPES = ("breakfast", "lunch", "dinner", "snack")
FLUID_KINDS = ("water", "juice", "tea", "milk", "soup", "other")
ALERT_SEVERITY = ("info", "warning", "critical")
ALERT_STATUS = ("active", "acknowledged", "resolved")
OBSERVATION_CATEGORIES = ("mood", "appetite", "sleep", "hygiene", "activity", "incident_note", "skin", "general")
OBSERVATION_SEVERITY = ("low", "medium", "high")
INCIDENT_TYPES = ("fall", "pain", "confusion", "wandering", "other")
INCIDENT_SEVERITY = ("low", "medium", "critical")
FEELINGS = ("good", "regular", "bad")
UPLOAD_PURPOSES = ("document", "observation_photo", "gallery_photo", "voice_note", "avatar", "chat_media")
UPLOAD_STATUS = ("pending", "uploaded")
DOCUMENT_CATEGORIES = ("prescription", "lab_result", "medical_report", "instruction", "other")
ASSISTANT_SENDERS = ("user", "assistant")
SOURCE_KINDS = ("vital", "medication", "observation", "alert", "document")
CHAT_KINDS = ("text", "voice", "photo", "assistant_reply", "system")
REACTION_KINDS = ("heart", "voice")
CONTENT_KINDS = ("joke", "news")
# appointment: cita médica (agenda del adulto mayor).
TASK_CATEGORIES = ("meal", "hygiene", "activity", "appointment", "other")
TASK_RECURRENCE = ("once", "daily")
TASK_STATUS = ("pending", "done", "skipped")
# Estado actual de una tarea diaria (daily_tasks.status, DAC05-203).
DAILY_TASK_STATUS = ("pending", "completed", "skipped")
PLANS = ("free", "premium")
STORES = ("google_play", "app_store")
CONTACT_CHANNELS = ("phone", "whatsapp", "email")
PRODUCT_CATEGORIES = ("mobility", "monitoring", "home_safety", "daily_care")
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
