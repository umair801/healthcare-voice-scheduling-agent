from pydantic_settings import BaseSettings
from pydantic import Field
from functools import lru_cache


class Settings(BaseSettings):
    # OpenAI
    openai_api_key: str = Field(..., env="OPENAI_API_KEY")

    # ElevenLabs
    elevenlabs_api_key: str = Field(..., env="ELEVENLABS_API_KEY")
    elevenlabs_voice_id_en: str = Field(..., env="ELEVENLABS_VOICE_ID_EN")
    elevenlabs_voice_id_es: str = Field(..., env="ELEVENLABS_VOICE_ID_ES")

    # Twilio
    twilio_account_sid: str = Field(..., env="TWILIO_ACCOUNT_SID")
    twilio_auth_token: str = Field(..., env="TWILIO_AUTH_TOKEN")
    twilio_phone_number: str = Field(..., env="TWILIO_PHONE_NUMBER")

    # Human transfer / escalation (Phase 5). One line, not a routing table --
    # a single staff line the whisper-transfer <Dial> rings; per-department
    # routing is a reasonable future refinement, not required for the
    # portfolio scope.
    human_transfer_number: str = Field(..., env="HUMAN_TRANSFER_NUMBER")

    # Outbound reminder calling window (Phase 5). Calls are only ever
    # placed when the CALLED PARTY's local clock is within
    # [calling_window_start_local, calling_window_end_local). Stored as
    # "HH:MM" 24h strings and parsed in core/calling_window.py rather than
    # datetime.time fields, since pydantic-settings reads them from a plain
    # env string. Defaults (9am-7pm) are intentionally narrower than the
    # legal outer bound (8am-9pm recipient local time under TCPA-style
    # rules for healthcare-related autodialed/prerecorded calls) to leave
    # a safety margin against clock drift and DST edge cases.
    clinic_timezone: str = Field(default="America/Chicago", env="CLINIC_TIMEZONE")
    calling_window_start_local: str = Field(default="09:00", env="CALLING_WINDOW_START_LOCAL")
    calling_window_end_local: str = Field(default="19:00", env="CALLING_WINDOW_END_LOCAL")

    # Supabase
    supabase_url: str = Field(..., env="SUPABASE_URL")
    supabase_service_key: str = Field(..., env="SUPABASE_SERVICE_KEY")

    # App
    app_env: str = Field(default="development", env="APP_ENV")
    app_port: int = Field(default=8000, env="APP_PORT")
    log_level: str = Field(default="INFO", env="LOG_LEVEL")
    base_url: str = Field(..., env="BASE_URL")
    frontend_url: str = Field(default="https://healthscheduler.datawebify.com/", env="FRONTEND_URL")

    # Clinic identity (used in prompts, whisper messages, voicemail scripts)
    clinic_name: str = Field(default="Riverside Family Clinic", env="CLINIC_NAME")

    model_config = {"env_file": ".env", "case_sensitive": False}


@lru_cache()
def get_settings() -> Settings:
    return Settings()
