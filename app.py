import os
import uuid
import shutil
import tempfile
import subprocess
from flask import Flask, request, jsonify

# CONFIG
DOCKER_IMAGE = "python:3.11-slim"
TIMEOUT_SECONDS = 10
MEMORY_LIMIT = "128m"
MAX_CHARS = 5000
MAX_OUTPUT_CHARS = 10000

# App
app = Flask(__name__, static_folder="static", static_url_path="/static")


def ensure_docker_image():
    """Try to pull the runtime image on startup to avoid first-run timeouts."""
    try:
        subprocess.run(
            ["docker", "pull", DOCKER_IMAGE],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )
    except Exception:
        # Non-fatal — runtime errors will be surfaced when handling requests.
        pass


def cleanup_containers_by_label(label):
    """Best-effort remove containers that have the given label."""
    try:
        ps = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"label={label}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        ids = [c.strip() for c in ps.stdout.splitlines() if c.strip()]
        if ids:
            subprocess.run(
                ["docker", "rm", "-f"] + ids,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
            )
    except Exception:
        pass


@app.route("/")
def index():
    return app.send_static_file("index.html")


@app.route("/run", methods=["POST"])
def run_code():
    data = request.get_json(silent=True)
    if not data or "code" not in data:
        return jsonify({"error": "Request JSON must contain 'code' field."}), 400

    code = data["code"]
    if not isinstance(code, str):
        return jsonify({"error": "'code' must be a string."}), 400

    if len(code) > MAX_CHARS:
        return jsonify({"error": f"Code too long (max {MAX_CHARS} characters)."}), 400

    run_id = uuid.uuid4().hex
    label = f"safe-run.id={run_id}"
    tmpdir = tempfile.mkdtemp(prefix=f"safe_run_{run_id}_")
    script_path = os.path.join(tmpdir, "script.py")

    try:
        with open(script_path, "w", encoding="utf-8") as f:
            f.write(code)

        docker_cmd = [
            "docker",
            "run",
            "--rm",
            "--label",
            label,
            "--network",
            "none",
            "--memory",
            MEMORY_LIMIT,
            "--pids-limit",
            "64",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "-v",
            f"{script_path}:/workspace/script.py:ro",
            DOCKER_IMAGE,
            "python",
            "/workspace/script.py",
        ]

        try:
            completed = subprocess.run(
                docker_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            cleanup_containers_by_label(label)
            return (
                jsonify({"error": f"Execution timed out after {TIMEOUT_SECONDS} seconds."}),
                408,
            )
        except FileNotFoundError:
            return jsonify({"error": "Docker CLI not found. Install Docker and ensure it is in PATH."}), 500
        except Exception as e:
            cleanup_containers_by_label(label)
            return jsonify({"error": "Internal server error while running container.", "detail": str(e)}), 500

        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        exitcode = completed.returncode

        output = stdout.strip() if stdout.strip() else stderr.strip()

        if len(output) > MAX_OUTPUT_CHARS:
            output = output[:MAX_OUTPUT_CHARS] + "\n...output truncated..."

        return jsonify({"output": output, "stderr": stderr.strip(), "exitcode": exitcode}), 200

    finally:
        try:
            shutil.rmtree(tmpdir)
        except Exception:
            pass


if __name__ == "__main__":
    ensure_docker_image()
    app.run(host="0.0.0.0", port=8000)
