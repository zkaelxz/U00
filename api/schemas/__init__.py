"""api/schemas -- the API contract: every request/response shape the
FastAPI routes expose, as Pydantic models, split into domain modules.

These are the only shapes a client (the React frontend, later the browser
extension) may rely on. They are deliberately *not* the SQLite row: internal
columns (stored filenames, last-error JSON, anything that names a path on
disk) are left out or reduced to a boolean, and `custom_tags` is a list instead
of the comma-joined text column, so the database schema can keep evolving
without breaking a client. Adding a field is a compatible change; renaming or
removing one is not -- bump `API_VERSION` when that has to happen.

Every name is re-exported here, so `from api.schemas import X` works for all
of them. `common` holds what several domain modules share; the other modules
import from `common` only.
"""

from api.schemas.common import *  # noqa: F401,F403
from api.schemas.system import *  # noqa: F401,F403
from api.schemas.diagnostics_setup import *  # noqa: F401,F403
from api.schemas.extension_access import *  # noqa: F401,F403
from api.schemas.bug_report import *  # noqa: F401,F403
from api.schemas.app_update import *  # noqa: F401,F403
from api.schemas.android_app import *  # noqa: F401,F403
from api.schemas.content_pack import *  # noqa: F401,F403
from api.schemas.account_prefs import *  # noqa: F401,F403
from api.schemas.setup import *  # noqa: F401,F403
from api.schemas.settings import *  # noqa: F401,F403
from api.schemas.resource_alerts import *  # noqa: F401,F403
from api.schemas.loaded_models import *  # noqa: F401,F403
from api.schemas.review import *  # noqa: F401,F403
from api.schemas.characters import *  # noqa: F401,F403
from api.schemas.word_replacements import *  # noqa: F401,F403
from api.schemas.translate import *  # noqa: F401,F403
from api.schemas.language_packs import *  # noqa: F401,F403
from api.schemas.vdb_names import *  # noqa: F401,F403
from api.schemas.library import *  # noqa: F401,F403
from api.schemas.library_admin import *  # noqa: F401,F403
from api.schemas.link_details import *  # noqa: F401,F403
from api.schemas.sources import *  # noqa: F401,F403
from api.schemas.reader import *  # noqa: F401,F403
from api.schemas.help import *  # noqa: F401,F403
from api.schemas.watch_party import *  # noqa: F401,F403
from api.schemas.novel_chapters import *  # noqa: F401,F403
from api.schemas.title_restructure import *  # noqa: F401,F403
from api.schemas.voice import *  # noqa: F401,F403
from api.schemas.voices import *  # noqa: F401,F403
from api.schemas.transcribe import *  # noqa: F401,F403
from api.schemas.source_suspect import *  # noqa: F401,F403
from api.schemas.misheard import *  # noqa: F401,F403
from api.schemas.timing_check import *  # noqa: F401,F403
from api.schemas.retranscribe_lines import *  # noqa: F401,F403
from api.schemas.three_run import *  # noqa: F401,F403
from api.schemas.real_model_check import *  # noqa: F401,F403
from api.schemas.subtitle_import import *  # noqa: F401,F403
from api.schemas.spend_history import *  # noqa: F401,F403
from api.schemas.pending_install import *  # noqa: F401,F403
from api.schemas.browser import *  # noqa: F401,F403
from api.schemas.ffmpeg_install import *  # noqa: F401,F403
from api.schemas.voice_engines import *  # noqa: F401,F403
from api.schemas.benchmark import *  # noqa: F401,F403
from api.schemas.queue import *  # noqa: F401,F403
from api.schemas.next_episode import *  # noqa: F401,F403
from api.schemas.cast import *  # noqa: F401,F403
from api.schemas.disk_usage import *  # noqa: F401,F403
from api.schemas.series import *  # noqa: F401,F403
from api.schemas.inbox import *  # noqa: F401,F403
from api.schemas.shared_glossary import *  # noqa: F401,F403
from api.schemas.quick_video import *  # noqa: F401,F403
from api.schemas.comic_editor import *  # noqa: F401,F403
from api.schemas.quality_check import *  # noqa: F401,F403
from api.schemas.resource_monitor import *  # noqa: F401,F403
from api.schemas.admin_users import *  # noqa: F401,F403
from api.schemas.backup import *  # noqa: F401,F403
from api.schemas.comic import *  # noqa: F401,F403
from api.schemas.engine_routing import *  # noqa: F401,F403
from api.schemas.job_stage import *  # noqa: F401,F403
from api.schemas.activity import *  # noqa: F401,F403
from api.schemas.usage import *  # noqa: F401,F403
from api.schemas.model_registry import *  # noqa: F401,F403
from api.schemas.saved_comics import *  # noqa: F401,F403
from api.schemas.sharing import *  # noqa: F401,F403
from api.schemas.sources_import import *  # noqa: F401,F403
from api.schemas.sources_tools import *  # noqa: F401,F403
from api.schemas.stronger_engine import *  # noqa: F401,F403
from api.schemas.web_search import *  # noqa: F401,F403
from api.schemas.asr_options import *  # noqa: F401,F403
from api.schemas.diagnostics_install import *  # noqa: F401,F403
from api.schemas.notification import *  # noqa: F401,F403
from api.schemas.sources_extraction import *  # noqa: F401,F403
from api.schemas.jellyfin import *  # noqa: F401,F403
from api.schemas.metadata_research import *  # noqa: F401,F403
from api.schemas.model_reeval import *  # noqa: F401,F403
from api.schemas.developer_mode import *  # noqa: F401,F403
from api.schemas.scanlate import *  # noqa: F401,F403
