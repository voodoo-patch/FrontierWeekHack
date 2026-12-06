import os
from contextlib import contextmanager
from time import perf_counter
from uuid import uuid4


class Trace:
    def __init__(self, tracer=None):
        self.tracer = tracer
        self.id = uuid4().hex

    @contextmanager
    def span(self, name: str, **attributes):
        if self.tracer is None:
            yield lambda **_: None
            return

        from opentelemetry.trace import Status, StatusCode

        with self.tracer.start_as_current_span(name, record_exception=False, set_status_on_exception=False) as span:
            self.id = f"{span.get_span_context().trace_id:032x}"
            start = perf_counter()
            span.set_attributes(attributes)
            try:
                yield lambda **values: span.set_attributes(values)
            except Exception as exc:
                span.set_attribute("error.type", type(exc).__name__)
                span.set_status(Status(StatusCode.ERROR))
                raise
            finally:
                span.set_attribute("elapsed_ms", (perf_counter() - start) * 1000)


def azure_trace(connection_string: str) -> Trace:
    if not connection_string:
        raise ValueError("set APPLICATIONINSIGHTS_CONNECTION_STRING to use --trace")
    os.environ["AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING"] = "true"
    os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "false"

    from azure.ai.projects.telemetry import AIProjectInstrumentor
    from azure.monitor.opentelemetry import configure_azure_monitor
    from opentelemetry.trace import get_tracer

    configure_azure_monitor(connection_string=connection_string)
    AIProjectInstrumentor().instrument()
    return Trace(get_tracer("pr-auto-merge"))
