import json
import os
from contextlib import nullcontext
from typing import Callable, ContextManager

from azure.ai.agentserver.invocations import InvocationAgentServerHost
from opentelemetry.trace import get_tracer
from starlette.requests import Request
from starlette.responses import JSONResponse

from .agents import Agents, LocalAgents, foundry_agents
from .fixtures import load_cases
from .snapshot import DemoSnapshot
from .telemetry import Trace
from .workflow import SimulatedRepository, assess_snapshot, run_workflow


AZURE_HOST = "PR_AUTO_MERGE_HOSTED"


def create_host(agent_scope: Callable[[], ContextManager[Agents]]) -> InvocationAgentServerHost:
    cases = load_cases()
    host = InvocationAgentServerHost()
    tracer = get_tracer("pr-auto-merge")

    @host.invoke_handler
    async def invoke(request: Request) -> JSONResponse:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 256_000:
                return JSONResponse({"error": "Payload exceeds the demo limit"}, status_code=413)
            body.extend(chunk)
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return JSONResponse({"error": "Expected a JSON request body"}, status_code=400)
        if isinstance(data, dict) and set(data) == {"demo_snapshot"}:
            try:
                snapshot = DemoSnapshot.model_validate(data["demo_snapshot"]).to_snapshot()
            except ValueError:
                return JSONResponse({"error": "Invalid versioned demo snapshot"}, status_code=400)
            with agent_scope() as agents:
                result = await assess_snapshot(snapshot, agents, trace=Trace(tracer))
            return JSONResponse(
                {**result, "recommendation_only": True}, status_code=502 if result["agent_error"] else 200,
            )
        if not isinstance(data, dict) or set(data) - {"case", "simulate_merge"}:
            return JSONResponse({"error": "Expected demo_snapshot alone or case with optional simulate_merge"},
                                status_code=400)
        case = data.get("case")
        simulate_merge = data.get("simulate_merge", False)
        if not isinstance(case, str) or case not in cases:
            return JSONResponse({"error": "case must name a bundled synthetic fixture"}, status_code=400)
        if type(simulate_merge) is not bool:
            return JSONResponse({"error": "simulate_merge must be a Boolean"}, status_code=400)

        with agent_scope() as agents:
            result = await run_workflow(
                SimulatedRepository(cases), case, agents, simulate_merge=simulate_merge, trace=Trace(tracer),
            )
        return JSONResponse(
            {**result, "simulation_only": True}, status_code=502 if result["agent_error"] else 200,
        )

    return host


def serve(*, local_fakes: bool) -> None:
    deployed = os.environ.get(AZURE_HOST) == "1"
    if local_fakes:
        if deployed:
            raise ValueError("Local stand-ins cannot be used in the deployed host")
        host = create_host(lambda: nullcontext(LocalAgents()))
    else:
        endpoint = os.environ.get("FOUNDRY_PROJECT_ENDPOINT") or os.environ.get("PROJECT_CONNECTION_STRING")
        model = os.environ.get("AZURE_AI_MODEL_DEPLOYMENT_NAME") or os.environ.get("MODEL_DEPLOYMENT_NAME")
        if not endpoint or not model:
            raise ValueError("Configure the Foundry project endpoint and model")
        host = create_host(lambda: foundry_agents(
            endpoint, model, invoke_only=True,
            managed_identity=deployed,
        ))
    host.run(host="0.0.0.0" if deployed else "127.0.0.1")
