import argparse
import os


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the fixture-only Foundry Invocations host.")
    parser.add_argument("--local-fakes", action="store_true", help="Use deterministic agents on loopback only.")
    args = parser.parse_args()
    os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "false"
    os.environ["ENABLE_INSTRUMENTATION_GENAI_CONTENT_CAPTURE"] = "false"
    os.environ["ENABLE_SENSITIVE_DATA"] = "false"

    from dotenv import load_dotenv

    from prototype.hosting import serve

    load_dotenv()
    serve(local_fakes=args.local_fakes)


if __name__ == "__main__":
    main()
