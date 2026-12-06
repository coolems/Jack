"""Backend-instance loaders for the SERVER config package.

Each module loads one hand-editable *_servers.json into frozen dataclass instances:
  llama.py         - local llama-server instances we spawn/attach (llama_servers.json)
  strata.py        - attach-only Strata endpoints       (strata_servers.json)
  deepseek.py      - hosted DeepSeek endpoints          (deepseek_servers.json)
  openai_backend.py- hosted OpenAI endpoints            (openai_servers.json)
  base.py / hosted.py - shared dataclass + validators + generic hosted loader.

config/config.py re-exports every public name from here so `from config import ...` keeps
working unchanged. Loader functions take their tuning constants as arguments because this
subpackage must not import config.config (circular).
"""

from .base import LlamaServerInstance, bearer_headers
from .hosted import HostedApiServerInstance
from .llama import LLAMA_SERVERS_FILE, get_llama_server_instances
from .strata import STRATA_SERVERS_FILE, StrataServerInstance, get_strata_server_instances, strata_auth_headers
from .deepseek import DEEPSEEK_SERVERS_FILE, DeepSeekServerInstance, deepseek_auth_headers, get_deepseek_server_instances
from .openai_backend import OPENAI_SERVERS_FILE, OpenAIServerInstance, get_openai_server_instances, openai_auth_headers

__all__ = [
    "LlamaServerInstance",
    "bearer_headers",
    "HostedApiServerInstance",
    "LLAMA_SERVERS_FILE",
    "get_llama_server_instances",
    "STRATA_SERVERS_FILE",
    "StrataServerInstance",
    "get_strata_server_instances",
    "strata_auth_headers",
    "DEEPSEEK_SERVERS_FILE",
    "DeepSeekServerInstance",
    "deepseek_auth_headers",
    "get_deepseek_server_instances",
    "OPENAI_SERVERS_FILE",
    "OpenAIServerInstance",
    "get_openai_server_instances",
    "openai_auth_headers",
]