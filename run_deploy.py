import argparse
import os
import subprocess
import sys

# Locate the project root (same folder as the compiled EXE, or script dir)
if getattr(sys, "frozen", False):
    # Running as compiled .exe — find the project root (parent of dist/)
    EXE_DIR = os.path.dirname(sys.executable)
    PROJECT_ROOT = os.path.abspath(os.path.join(EXE_DIR, ".."))
else:
    PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


def run(cmd: list[str], cwd: str = PROJECT_ROOT) -> int:
    print(f"\n>>> {' '.join(cmd)}\n", flush=True)
    try:
        result = subprocess.run(cmd, cwd=cwd)
        return result.returncode
    except Exception as exc:
        print(f"[ERROR] Failed to execute command {' '.join(cmd)}: {exc}", file=sys.stderr)
        return -1


def deployCompose(concurrency: int | None = None) -> None:
    print("=" * 60)
    print("  Archive Extractor — Docker Compose Mode")
    print("  App   → http://localhost:8081")
    print("  DB    → localhost:5433")
    if concurrency is not None:
        print(f"  Concurrency limit: {concurrency}")
    print("=" * 60)

    if concurrency is not None:
        os.environ["CONCURRENCY"] = str(concurrency)

    rc = run(["docker-compose", "up", "--build", "-d"])
    if rc != 0:
        print(f"\n[ERROR] docker-compose exited with code {rc}", file=sys.stderr)
        sys.exit(rc)

    print("\n[OK] Stack is up. Streaming logs (Ctrl-C to stop watching)…\n")
    run(["docker-compose", "logs", "-f"])


def deployStandalone(concurrency: int | None = None) -> None:
    print("=" * 60)
    print("  Archive Extractor — Standalone Docker Mode")
    print("  App   → http://localhost:8080")
    if concurrency is not None:
        print(f"  Concurrency limit: {concurrency}")
    print("=" * 60)

    # Read env from .env file for standalone run
    env_file = os.path.join(PROJECT_ROOT, ".env")
    env_args: list[str] = []
    if os.path.isfile(env_file):
        with open(env_file) as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    env_args += ["-e", line]

    if concurrency is not None:
        env_args += ["-e", f"CONCURRENCY={concurrency}"]

    # 1. Build image
    rc = run(["docker", "build", "-t", "archive-extractor", "."])
    if rc != 0:
        print(f"\n[ERROR] docker build exited with code {rc}", file=sys.stderr)
        sys.exit(rc)

    # 2. Run container
    docker_run_cmd = [
        "docker", "run", "--rm",
        "-p", "8080:8080",
        *env_args,
        "archive-extractor",
    ]
    rc = run(docker_run_cmd)
    if rc != 0:
        print(f"\n[ERROR] docker run exited with code {rc}", file=sys.stderr)
        sys.exit(rc)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="archive-extractor",
        description="Deploy the Archive File Extractor service.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--mode",
        choices=["compose", "standalone"],
        default="compose",
        help="Deployment mode: 'compose' (default) or 'standalone'.",
    )
    parser.add_argument(
        "--concurrency", "-c",
        type=int,
        help="Number of parallel worker threads for extraction jobs (sensible default is based on CPU count + 4).",
    )
    args = parser.parse_args()

    if args.mode == "standalone":
        deployStandalone(concurrency=args.concurrency)
    else:
        deployCompose(concurrency=args.concurrency)



if __name__ == "__main__":
    main()
