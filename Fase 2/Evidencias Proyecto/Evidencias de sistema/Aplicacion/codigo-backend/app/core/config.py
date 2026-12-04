"""Configuración del backend, leída de variables de entorno (o de un archivo .env).

En Azure (App Service) los valores sensibles vienen de Azure Key Vault mediante referencias
@Microsoft.KeyVault(...) en la configuración (infra/deploy.ps1, paso keyvault; DAC05-193);
en local se usan los de .env (ver .env.example). Ningún secreto se guarda en el repositorio.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = Field(default="dev", description="dev | test | prod")
    api_prefix: str = "/api/v1"

    # Base de datos: Azure Database for PostgreSQL (Flexible Server).
    database_url: str = "postgresql+asyncpg://agecare:agecare@localhost:5432/agecare"
    database_ssl: bool = False  # true en Azure

    # Sesiones (sección 2.2 de la especificación).
    jwt_secret: str = "cambiar-en-produccion"
    jwt_issuer: str = "agecare-api"
    access_token_minutes: int = 30
    refresh_token_days: int = 30
    password_reset_minutes: int = 30
    invitation_days: int = 7
    login_max_attempts: int = 5
    login_lock_minutes: int = 15

    # URLs públicas.
    public_base_url: str = "http://localhost:8000"
    invite_base_url: str = "https://agecare.app/invite"

    # Archivos: Azure Blob Storage con SAS. Sin cadena de conexión se usa
    # almacenamiento local (solo desarrollo).
    azure_storage_connection_string: str | None = None
    azure_storage_container: str = "agecare"
    # Documentos del expediente médico: contenedor privado aparte, con su propia política de
    # ciclo de vida (DAC05-213).
    azure_storage_documents_container: str = "medical-documents"
    # Fotos de observaciones de la cuidadora: contenedor privado aparte (DAC05-208).
    azure_storage_observations_container: str = "care-observations"
    local_storage_dir: str = "./storage"

    # IA y servicios cognitivos (opcionales).
    anthropic_api_key: str | None = None
    assistant_model: str = "claude-opus-5-5"
    azure_speech_key: str | None = None
    azure_speech_region: str | None = None
    azure_doc_intelligence_endpoint: str | None = None
    azure_doc_intelligence_key: str | None = None

    # Push vía FCM (HTTP v1). Sin credenciales, las notificaciones solo se registran en el log.
    fcm_project_id: str | None = None
    fcm_service_account_json: str | None = None
    # Clave compartida con la que el wearable reporta eventos críticos (X-Device-Key, DAC05-192).
    # Sin valor, ese endpoint solo acepta token Bearer.
    device_api_key: str | None = None

    default_timezone: str = "America/Santiago"

    # Procesos en segundo plano (sección 16.1): dosis vencidas, wearable sin datos.
    background_jobs_enabled: bool = True
    background_jobs_interval_sec: int = 60

    # Solo para demos con la app actual: permite que el rol familiar realice acciones
    # que el contrato reserva a cuidadora/médico (crear medicamentos, registrar dosis, SOS).
    demo_permissive_roles: bool = False

    cors_origins: list[str] = ["*"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
