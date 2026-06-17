"""
archive-extractor launcher
==========================
Self-contained Python launcher compiled to a single Windows EXE via PyInstaller.

Usage
-----
  archive-extractor.exe                     # Docker Compose mode (default)
  archive-extractor.exe --mode compose      # Same as above
  archive-extractor.exe --mode standalone   # Standalone Docker container
  archive-extractor.exe --help              # Show this help

Modes
-----
  compose (default):
      Runs `docker-compose up --build -d` in the project directory.
      App is exposed on port 8081, Postgres on port 5433.

  standalone:
      Runs `docker build` then `docker run` with environment variables
      read from the .env file. App is exposed on port 8080.
"""

import argparse
import os
import subprocess
import sys

# ---------------------------------------------------------------------------
# Locate the project root (same folder as the compiled EXE, or script dir)
# ---------------------------------------------------------------------------
if getattr(sys, "frozen", False):
    # Running as compiled .exe — find the project root (parent of dist/)
    EXE_DIR = os.path.dirname(sys.executable)
    PROJECT_ROOT = os.path.abspath(os.path.join(EXE_DIR, ".."))
else:
    PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


def run(cmd: list[str], cwd: str = PROJECT_ROOT) -> int:
    """Run a subprocess, streaming output to the terminal. Return exit code."""
    print(f"\n>>> {' '.join(cmd)}\n", flush=True)
    result = subprocess.run(cmd, cwd=cwd)
    return result.returncode


def deploy_compose(concurrency: int | None = None) -> None:
    """Build images and start services via Docker Compose."""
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


def deploy_standalone(concurrency: int | None = None) -> None:
    """Build the Docker image and run a standalone container."""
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
        deploy_standalone(concurrency=args.concurrency)
    else:
        deploy_compose(concurrency=args.concurrency)


if __name__ == "__main__":
    main()
