from __future__ import annotations

import base64
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import plotly.io as pio

from typing import Dict, TypedDict, Optional

from domain.entities.user import Admin, Doctor, Patient, User
from domain.repositories import (
    IUserRepository,
    IScoreRepository,
    IQuestionAnswerRepository,
)
from domain.services.security import PasswordHasher
from domain.unit_of_work import IUnitOfWork
from helpers.debugger.logger import AbstractLogger
from helpers.enums.user_role import UserRole
from helpers.exceptions.user_exceptions import (
    InvalidCredentialsException,
    UserNotFoundException,
    UserRoleConflictException,
)
from application.services.admin_service import AdminService
from application.services.doctor_service import DoctorService
from application.services.patient_service import PatientService
from application.services.token_service import TokenService
from helpers.factories.adapter_factories import AbstractAdapterFactory
from models.associations import UserCodeAssociation
from models.doctor import Doctor as DoctorModel
from models.patient import Patient as PatientModel
from models.score import Score
from models.user import User as UserModel

class PatientRolePayload(TypedDict):
    """Patient role-specific data."""
    ailments: Optional[str]
    gender: str
    age: int
    treatments: Optional[str]
    height_cm: float
    weight_kg: float
    doctors: list[str]

class DoctorRolePayload(TypedDict):
    """Doctor role-specific data."""
    gender: str
    patients: list[str]

class AdminRolePayload(TypedDict):
    """Admin role-specific data (empty)."""
    pass

class PatientPayload(TypedDict):
    """Patient basic information with role-specific data."""
    email: str
    name: str
    surname: str
    role: PatientRolePayload

class QuestionData(TypedDict):
    """Basic question information."""
    id: str
    text: str
    question_type: str
    difficulty: float

class AnalysisMetrics(TypedDict):
    """Analysis metrics from question answer."""
    pass

class QuestionPayload(TypedDict):
    """Answered question with analysis metrics."""
    question: QuestionData
    answer_text: str
    answered_at: str
    analysis: AnalysisMetrics

class ScorePayload(TypedDict):
    """Activity score information for a patient."""
    activity_id: str
    activity_title: str
    activity_type: Optional[str]
    completed_at: str
    score: float
    seconds_to_finish: float

class GraphFilePayload(TypedDict):
    """Base64-encoded HTML graph file."""
    filename: str
    content_type: str
    content: str

class LoginResult(TypedDict):
    """
    Payload returned after authenticating a user.

    Fields:
        access_token: JWT token for the authenticated session.
        already_responded_today: Indicates whether a patient has answered their daily question today.
            For non-patient users, this is always False.
    """
    access_token: str
    already_responded_today: bool

class PatientData(TypedDict):
    """Complete patient data including demographics, scores, questions and graphs."""
    patient: PatientPayload
    scores: list[ScorePayload]
    questions: list[QuestionPayload]
    graph_files: list[GraphFilePayload]

class UserService:
    """
    Application service for user-level concerns (auth, user dispatch).
    Delegates role-specific operations to dedicated services.
    """

    GRAPH_TMP_DIR = Path(__file__).resolve().parent.parent.parent / "tmp"
    GRAPH_CACHE_DIR = Path("/tmp/bitsx_graph_cache")

    logger = AbstractLogger.get_instance()

    def __init__(
        self,
        user_repo: IUserRepository,
        patient_service: PatientService,
        doctor_service: DoctorService,
        admin_service: AdminService,
        uow: IUnitOfWork,
        hasher: PasswordHasher,
        token_service: TokenService,
        score_repo: IScoreRepository,
        question_answer_repo: IQuestionAnswerRepository,
        adapter_factory: AbstractAdapterFactory,
    ):
        self.user_repo = user_repo
        self.patient_service = patient_service
        self.doctor_service = doctor_service
        self.admin_service = admin_service
        self.uow = uow
        self.hasher = hasher
        self.token_service = token_service
        self.score_repo = score_repo
        self.question_answer_repo = question_answer_repo
        self.adapter_factory = adapter_factory

    def register_patient(self, data: dict) -> Patient:
        return self.patient_service.register_patient(data)

    def register_doctor(self, data: dict) -> Doctor:
        return self.doctor_service.register_doctor(data)

    def register_admin(self, email: str, password: str, name: str, surname: str) -> Admin:
        return self.admin_service.register_admin(email, password, name, surname)
    
    def create_access_token(self, email: str, expiration: Optional[timedelta] = None) -> str:
        return self.token_service.generate(email, expiration)

    def create_report_token(self, email: str, expiration: timedelta) -> str:
        return self.token_service.generate_report_token(email, expiration)

    def login(self, email: str, password: str) -> LoginResult:
        user = self.user_repo.get_by_email(email)
        if user is None:
            raise InvalidCredentialsException("Correu o contrassenya no vàlids.")
        if not user.check_password(password, self.hasher):
            raise InvalidCredentialsException("Correu o contrassenya no vàlids.")

        access_token = self.create_access_token(user.email)
        already_responded_today = self.has_answered_daily_question_today(user)
        return {
            "access_token": access_token,
            "already_responded_today": already_responded_today,
        }

    def refresh_token(self, email: str, expiration: Optional[float] = None) -> str:
        time_delta = timedelta(hours=expiration) if expiration is not None else None
        return self.create_access_token(email, time_delta)

    def has_answered_daily_question_today(
        self,
        user: User,
        reference_time: Optional[datetime] = None,
    ) -> bool:
        """
        Check whether a patient has answered any daily question today.

        Parameters:
            user (User): The user to check. If the user is not a Patient, returns False.
            reference_time (Optional[datetime]): Reference time for testing purposes. If None, uses current time.

        Returns:
            bool: True if the patient has answered a daily question today, False otherwise or if not a patient.

        Side-effects:
            None.

        Exceptions raised:
            None directly. Returns False for non-patient users.
        """
        if not isinstance(user, Patient):
            return False
        return self.question_answer_repo.has_answered_today(user.email, reference_time)

    def get_user(self, email: str) -> User:
        user = self.user_repo.get_by_email(email)
        if user is None:
            raise UserNotFoundException("Usuari no trobat.")
        return user
    
    def get_user_by_token(self, token: str) -> User:
        email = self.token_service.parse(token)
        return self.get_user(email)

    def update_user(self, email: str, update_data: dict) -> User:
        user = self.user_repo.get_by_email(email)
        if user is None:
            raise UserNotFoundException("Usuari no trobat.")

        if user.role == UserRole.PATIENT:
            return self.patient_service.update_patient(email, update_data)
        if user.role == UserRole.DOCTOR:
            return self.doctor_service.update_doctor(email, update_data)
        if user.role == UserRole.ADMIN:
            return self.admin_service.update_admin(email, update_data)
        raise UserRoleConflictException("L'usuari ha de tenir assignat exactament un únic rol.")

    def delete_user(self, email: str) -> None:
        user = self.user_repo.get_by_email(email)
        if user is None:
            raise UserNotFoundException("Usuari no trobat.")

        # Perform explicit clean-up to avoid relying on DB ON DELETE cascades.
        session = getattr(self.uow, "session", None)
        with self.uow:
            if session is not None:
                # Remove reset codes linked to this user (avoid stale identity in session).
                code_assoc = session.get(UserCodeAssociation, email)
                if code_assoc:
                    session.delete(code_assoc)
                else:
                    session.query(UserCodeAssociation).filter(UserCodeAssociation.user_email == email).delete(
                        synchronize_session=False
                    )

                if isinstance(user, Patient):
                    patient_model = session.get(PatientModel, email)
                    if patient_model:
                        # Clear associations explicitly
                        patient_model.doctors.clear()
                        patient_model.question_answers.clear()
                        session.query(Score).filter(Score.patient_email == email).delete(
                            synchronize_session=False
                        )
                        session.flush()
                        session.delete(patient_model)
                elif isinstance(user, Doctor):
                    doctor_model = session.get(DoctorModel, email)
                    if doctor_model:
                        doctor_model.patients.clear()
                        session.flush()
                        session.delete(doctor_model)
                else:
                    user_model = session.get(UserModel, email)
                    if user_model:
                        session.delete(user_model)
            else:
                # Fallback for unit of work implementations without direct session access.
                self.user_repo.remove(user)
            self.uow.commit()

    def get_patient_data(self, requester: User, patient: Patient, graph_format: str = 'png') -> PatientData:
        """
        Assemble a comprehensive payload for the given patient including basic
        demographics, activity scores, answered questions and generated graph
        files. The caller must supply a user (requester) authorized to view the
        patient.

        Args:
            requester (User): The user requesting the data.  Must be an admin,
                assigned doctor or the patient themselves.
            patient (Patient): The patient whose data is being requested.
            graph_format (str): The format for graph files

        Returns:
            dict: A dictionary ready to be serialized as JSON containing:
                - ``patient``: basic patient information as returned by
                  ``Patient.to_dict()``.
                - ``scores``: list of score objects with activity metadata.
                - ``questions``: list of answered questions with analysis metrics.
                - ``graph_files``: fragments HTML (div + script Plotly) codificats en base64; es poden injectar des de frontend (p. ex. WebView de Flutter via ``loadHtmlString``).

        Raises:
            PermissionError: If the requester is not authorized to view the
                patient's data.
        """
        if isinstance(requester, Admin):
            authorized = True
        elif isinstance(requester, Doctor) and patient.email in requester.patient_emails:
            authorized = True
        elif isinstance(requester, Patient) and requester.email == patient.email:
            authorized = True
        else:
            authorized = False
        if not authorized:
            raise PermissionError("No tens permís per accedir a les dades d'aquest pacient.")

        patient_payload = patient.to_dict()
        doctor_details = [
            {
                "name": doctor.name,
                "surname": doctor.surname,
                "gender": doctor.gender.value if doctor.gender else None,
            }
            for doctor in patient.doctors
        ]
        patient_payload.setdefault("role", {})["doctor_details"] = doctor_details

        try:
            score_objects = self.score_repo.list_by_patient(patient.email)
        except Exception:
            score_objects = []
        scores_list = []
        for score in score_objects:
            scores_list.append({
                "activity_id": str(score.activity.id),
                "activity_title": score.activity.title,
                "activity_type": score.activity.activity_type.value if score.activity.activity_type else None,
                "completed_at": score.completed_at.isoformat(),
                "score": score.score,
                "seconds_to_finish": score.seconds_to_finish,
            })

        # Retrieve answered questions with metrics
        try:
            answered = self.question_answer_repo.list_by_patient(patient.email)
        except Exception:
            answered = []
        questions_list = [qa.to_dict() for qa in answered]

        # Build graph definitions using the adapter
        graphs: Dict[str, dict] = {}
        graphic_adapter = self.adapter_factory.get_graphic_adapter()
        try:
            graphs.update(graphic_adapter.create_score_graphs(score_objects))
            graphs.update(graphic_adapter.create_question_graphs(answered))
        except Exception:
            # Graph generation is optional; if it fails, leave graphs empty
            graphs = {}

        graph_files: list[dict] = []
        if graphs:
            try:
                graph_files = self._build_graph_files(graphs, fmt=graph_format)
            except Exception as e:
                self.logger.error("Error generating graph files for patient data", module="UserService", error=e)
                graph_files = []

        return {
            "patient": patient_payload,
            "scores": scores_list,
            "questions": questions_list,
            "graph_files": graph_files,
        }

    def _build_graph_files(self, graphs: Dict[str, dict], fmt: str = 'html') -> list[dict]:
        """
        Persist graph figures avoiding re-generation via content hashing.
        Args:
            graphs (Dict[str, dict]): Mapping of graph names to Plotly figure dicts.
            fmt (str): Format of the graph files to generate ('png' or 'html').
        Returns:
            list[dict]: List of graph file payloads with base64-encoded content.
        """
        self.GRAPH_TMP_DIR.mkdir(parents=True, exist_ok=True)
        self.GRAPH_CACHE_DIR.mkdir(parents=True, exist_ok=True)

        created_files: list[dict] = []

        try:
            for name, figure in graphs.items():
                sanitized_name = name.replace(" ", "_")
                
                fig_str = json.dumps(figure, sort_keys=True)
                unique_identifier = f"{fig_str}_{fmt}_scale2"
                file_hash = hashlib.md5(unique_identifier.encode('utf-8')).hexdigest()
                
                cache_path = self.GRAPH_CACHE_DIR / f"{file_hash}.{fmt}"
                
                raw_bytes = None

                if cache_path.exists():
                    raw_bytes = cache_path.read_bytes()
                else:
                    if fmt == "png":
                        raw_bytes = pio.to_image(figure, format="png", width=800, height=400, scale=2)
                    else:
                        html_content = self._figure_to_html(name, figure)
                        raw_bytes = html_content.encode("utf-8")
                    
                    cache_path.write_bytes(raw_bytes)

                encoded_content = base64.b64encode(raw_bytes).decode("ascii")

                content_type = "image/png" if fmt == "png" else "text/html"
                filename = f"{sanitized_name}.{fmt}"

                created_files.append({
                    "filename": filename,
                    "content_type": content_type,
                    "content": encoded_content,
                })

            return created_files
        finally:
            self._cleanup_tmp_graph_dir()

    def _figure_to_html(self, title: str, figure: dict) -> str:
        """
        Render an embeddable HTML fragment (div + script) for Plotly.

        The fragment loads Plotly from CDN only if it is not already present in
        the embedding document. It is intended to be consumed as `srcdoc` of an
        <iframe> or injected into a wrapper element that allows script
        execution.
        """
        figure_id = f"plot_{title}".replace(" ", "_").replace("-", "_")
        data_json = json.dumps(figure.get("data", []))
        layout = figure.get("layout", {}) or {}
        layout.setdefault("title", title)
        layout_json = json.dumps(layout)
        return f"""<div id="{figure_id}" style="width:100%;min-height:360px;"></div>
<script>
(function() {{
  const render = () => Plotly.newPlot("{figure_id}", {data_json}, {layout_json}, {{responsive: true}});
  if (window.Plotly) {{
    render();
    return;
  }}
  const script = document.createElement("script");
  script.src = "https://cdn.plot.ly/plotly-latest.min.js";
  script.onload = render;
  document.head.appendChild(script);
}})();
</script>"""

    def _cleanup_tmp_graph_dir(self) -> None:
        """
        Remove all files inside the graph tmp directory.
        """
        if not self.GRAPH_TMP_DIR.exists():
            return
        for file in self.GRAPH_TMP_DIR.iterdir():
            if file.is_file():
                file.unlink(missing_ok=True)
