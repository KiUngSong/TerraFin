import os
from pathlib import Path
from threading import Lock

from TerraFin.env import resolve_state_dir

from ..contracts.definitions import build_default_agent_definition_registry
from ..models.providers.anthropic import TerraFinAnthropicMessagesProvider
from ..models.providers.google import TerraFinGoogleResponsesProvider
from ..models.providers.openai import TerraFinOpenAIResponsesProvider
from ..models.runtime import TerraFinModelProviderRegistry, TerraFinProviderRoutedModelClient
from ..runtime.capability import build_default_capability_registry
from ..runtime.hosted import TerraFinHostedAgentRuntime
from ..runtime.loop import TerraFinHostedAgentLoop
from ..storage.session_store import SQLiteHostedSessionStore
from ..storage.transcript_store import HostedTranscriptStore
from .service import TerraFinAgentService


_HOSTED_AGENT_LOOP: TerraFinHostedAgentLoop | None = None
_HOSTED_AGENT_LOOP_LOCK = Lock()


def build_hosted_model_provider_registry() -> TerraFinModelProviderRegistry:
    registry = TerraFinModelProviderRegistry()
    registry.register(TerraFinOpenAIResponsesProvider())
    registry.register(TerraFinGoogleResponsesProvider())
    registry.register(TerraFinAnthropicMessagesProvider())
    return registry


def build_hosted_agent_loop(*, claim_foreign_tasks: bool = True) -> TerraFinHostedAgentLoop:
    model_registry = build_hosted_model_provider_registry()
    default_model = model_registry.resolve_default_model_ref()
    service = TerraFinAgentService()
    capability_registry = build_default_capability_registry(service)
    session_db_path = Path(
        os.environ.get(
            "TERRAFIN_AGENT_SESSION_DB_PATH",
            str(resolve_state_dir() / "hosted_agent_sessions.sqlite3"),
        )
    )
    transcript_root = Path(
        os.environ.get(
            "TERRAFIN_AGENT_TRANSCRIPT_DIR",
            str(resolve_state_dir() / "agent"),
        )
    )
    runtime = TerraFinHostedAgentRuntime(
        service=service,
        capability_registry=capability_registry,
        agent_registry=build_default_agent_definition_registry(include_gurus=True),
        session_store=SQLiteHostedSessionStore(
            db_path=session_db_path,
            service=service,
            registry=capability_registry,
        ),
        transcript_store=HostedTranscriptStore(root_dir=transcript_root),
        default_runtime_model=default_model,
        default_require_human_approval_for_side_effects=True,
        default_require_human_approval_for_background_tasks=False,
        claim_foreign_tasks=claim_foreign_tasks,
    )
    model_client = TerraFinProviderRoutedModelClient(
        registry=model_registry,
        default_model=default_model,
    )
    return TerraFinHostedAgentLoop(runtime=runtime, model_client=model_client)


def _sync_hosted_agent_loop_defaults(loop: TerraFinHostedAgentLoop) -> TerraFinHostedAgentLoop:
    registry = getattr(getattr(loop, "model_client", None), "registry", None)
    resolve_default = getattr(registry, "resolve_default_model_ref", None)
    if not callable(resolve_default):
        return loop
    desired_default = resolve_default()
    current_default = getattr(loop.model_client, "default_model", None)
    if current_default is None or current_default.model_ref != desired_default.model_ref:
        loop.model_client.default_model = desired_default
        loop.runtime.default_runtime_model = desired_default
    return loop


def get_hosted_agent_loop(*, claim_foreign_tasks: bool = True) -> TerraFinHostedAgentLoop:
    # `claim_foreign_tasks` applies only when this call builds the loop. A process
    # that only issues short client calls passes False, so its dispatcher runs
    # the tasks it starts and leaves every other task to the server.
    global _HOSTED_AGENT_LOOP

    if _HOSTED_AGENT_LOOP is not None:
        return _sync_hosted_agent_loop_defaults(_HOSTED_AGENT_LOOP)

    with _HOSTED_AGENT_LOOP_LOCK:
        if _HOSTED_AGENT_LOOP is None:
            _HOSTED_AGENT_LOOP = build_hosted_agent_loop(claim_foreign_tasks=claim_foreign_tasks)
        return _sync_hosted_agent_loop_defaults(_HOSTED_AGENT_LOOP)


def hosted_tasks_running() -> bool:
    """Whether this process's hosted loop, if built, is running a background task. Never builds the loop."""
    loop = _HOSTED_AGENT_LOOP
    return loop is not None and loop.runtime.has_running_tasks()


def reset_hosted_agent_loop() -> None:
    global _HOSTED_AGENT_LOOP
    with _HOSTED_AGENT_LOOP_LOCK:
        if _HOSTED_AGENT_LOOP is not None:
            _HOSTED_AGENT_LOOP.runtime.shutdown()
        _HOSTED_AGENT_LOOP = None
