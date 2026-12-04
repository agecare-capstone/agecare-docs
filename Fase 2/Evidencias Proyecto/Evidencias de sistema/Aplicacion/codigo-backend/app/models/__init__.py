"""Importa todos los modelos para que Alembic y SQLAlchemy los registren en Base.metadata."""

from app.models.accounts import (  # noqa: F401
    AccessLog,
    NotificationSetting,
    PasswordResetToken,
    PushDevice,
    RefreshToken,
    User,
    UserPreference,
)
from app.models.health import (  # noqa: F401
    Medication,
    MedicationDay,
    MedicationTime,
    ScheduledDose,
    VitalReading,
    VitalThreshold,
)
from app.models.journal import (  # noqa: F401
    Alert,
    Document,
    ElderCheckin,
    HandoverNote,
    Incident,
    Observation,
    SosEvent,
    Upload,
)
from app.models.nutrition import FluidLog, MealLog, NutritionSettings  # noqa: F401
from app.models.patients import Invitation, Patient, PatientCondition, PatientMember, Wearable  # noqa: F401
from app.models.social import (  # noqa: F401
    AssistantConversation,
    AssistantMessage,
    AssistantMessageSource,
    CaregiverCertification,
    CaregiverCheckin,
    CaregiverLanguage,
    CaregiverProfile,
    CaregiverReview,
    CaregiverSpecialty,
    CaregiverSubscription,
    CaregiverZone,
    CareTask,
    CareTaskCompletion,
    ChatMessage,
    ChatReadPointer,
    ContactRequest,
    ContentItem,
    JobOffer,
    MarketplaceProduct,
    Photo,
    PhotoReaction,
    ProductPhoto,
)
