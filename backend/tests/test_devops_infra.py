"""Infrastructure tests: the deployment files themselves (k8s, docker compose, Dockerfiles, nginx).
These catch DEV-08/09/10/11/16 in CI before anything is deployed."""
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
K8S = ROOT / "k8s"
pytestmark = pytest.mark.infra


def _k8s_docs():
    kust = yaml.safe_load((K8S / "kustomization.yaml").read_text())
    docs = []
    for res in kust.get("resources", []):
        for d in yaml.safe_load_all((K8S / res).read_text()):
            if d:
                docs.append(d)
    return docs


def _kind(kind):
    return [d for d in _k8s_docs() if d.get("kind") == kind]


def _backend():
    dep = next(d for d in _kind("Deployment") if d["metadata"]["name"] == "readmind-api")
    return dep, dep["spec"]["template"]["spec"]["containers"][0]


@pytest.mark.issue("DEV-09")
@pytest.mark.journey("Deploy & health checks")
def test_every_volume_claim_is_defined():
    """`kubectl apply -k k8s/` must not leave pods Pending on a PVC that does not exist."""
    defined = {d["metadata"]["name"] for d in _kind("PersistentVolumeClaim")}
    for dep in _kind("Deployment"):
        for v in dep["spec"]["template"]["spec"].get("volumes", []):
            claim = (v.get("persistentVolumeClaim") or {}).get("claimName")
            if claim:
                assert claim in defined, f"{dep['metadata']['name']} mounts PVC '{claim}' which is not defined"


@pytest.mark.issue("DEV-09")
@pytest.mark.journey("Deploy & health checks")
def test_shared_data_volume_supports_multiple_replicas():
    """With 2–6 replicas (HPA) every pod mounts the data volume, so it must be ReadWriteMany."""
    dep, _ = _backend()
    hpa = next((h for h in _kind("HorizontalPodAutoscaler")
                if h["spec"]["scaleTargetRef"]["name"] == dep["metadata"]["name"]), None)
    max_replicas = (hpa or {}).get("spec", {}).get("maxReplicas", dep["spec"].get("replicas", 1))
    claim = next(v["persistentVolumeClaim"]["claimName"] for v in dep["spec"]["template"]["spec"]["volumes"]
                 if v.get("persistentVolumeClaim"))
    pvc = next(p for p in _kind("PersistentVolumeClaim") if p["metadata"]["name"] == claim)
    if max_replicas > 1:
        assert "ReadWriteMany" in pvc["spec"]["accessModes"]


@pytest.mark.issue("DEV-08")
@pytest.mark.journey("Deploy & health checks")
def test_probes_check_the_right_things():
    """Liveness = process alive; readiness = dependencies usable. Same endpoint for both hides outages."""
    _, c = _backend()
    live = c["livenessProbe"]["httpGet"]["path"]
    ready = c["readinessProbe"]["httpGet"]["path"]
    assert live != ready, f"liveness and readiness both use {live}"
    assert ready == "/api/health/ready" and live == "/api/health/live"


@pytest.mark.issue("DEV-08")
@pytest.mark.journey("Deploy & health checks")
def test_compose_frontend_waits_for_healthy_backend():
    """docker compose must not start nginx (and serve 502s) before the backend is healthy."""
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    dep = compose["services"]["frontend"].get("depends_on", {})
    assert isinstance(dep, dict) and dep.get("backend", {}).get("condition") == "service_healthy", dep


@pytest.mark.issue("DEV-10")
@pytest.mark.journey("Deploy & health checks")
def test_slow_starting_pods_are_not_killed():
    """A startupProbe gives model loading time before liveness can restart the pod."""
    _, c = _backend()
    sp = c.get("startupProbe")
    assert sp, "no startupProbe: liveness kills pods that are still loading models"
    assert sp["failureThreshold"] * sp["periodSeconds"] >= 180


@pytest.mark.issue("DEV-10")
@pytest.mark.journey("Deploy & health checks")
def test_models_are_baked_into_the_image():
    """New pods must not download ~1 GB of models into an emptyDir on their first request."""
    dockerfile = (ROOT / "backend" / "Dockerfile").read_text()
    assert "HF_HOME" in dockerfile and "PRELOAD_MODELS" in dockerfile
    dep, c = _backend()
    empty = {v["name"] for v in dep["spec"]["template"]["spec"].get("volumes", []) if "emptyDir" in v}
    for m in c.get("volumeMounts", []):
        assert not (m["name"] in empty and "huggingface" in m["mountPath"]), "model cache on emptyDir"


@pytest.mark.issue("DEV-11")
@pytest.mark.journey("Deploy & health checks")
def test_images_are_not_stale_after_deploy():
    """`:latest` + IfNotPresent means nodes keep running the old image after a release."""
    for dep in _kind("Deployment"):
        for c in dep["spec"]["template"]["spec"]["containers"]:
            if c["image"].endswith(":latest") or ":" not in c["image"]:
                assert c.get("imagePullPolicy") == "Always", f"{c['name']}: {c['image']} with IfNotPresent"


@pytest.mark.issue("DEV-11")
@pytest.mark.journey("Deploy & health checks")
def test_index_html_is_never_cached():
    """Browsers must fetch a fresh index.html after a deploy; hashed assets can be cached forever."""
    conf = (ROOT / "frontend" / "nginx.conf").read_text()
    assert "no-cache" in conf and "immutable" in conf


@pytest.mark.issue("DEV-11")
@pytest.mark.journey("Deploy & health checks")
def test_builds_carry_their_git_sha():
    """Both images record the commit they were built from (shown in /api/version and the UI)."""
    for f in ("backend/Dockerfile", "frontend/Dockerfile"):
        assert "GIT_SHA" in (ROOT / f).read_text(), f


@pytest.mark.issue("DEV-16")
@pytest.mark.journey("Deploy & health checks")
def test_production_cors_is_not_wildcard():
    """Production must list the real origin instead of allowing every website."""
    cm = next(d for d in _kind("ConfigMap") if d["metadata"]["name"] == "readmind-config")
    origins = cm["data"].get("CORS_ORIGINS", "*")
    assert origins.strip() != "*" and "*" not in origins.split(","), origins


@pytest.mark.issue("DEV-08")
@pytest.mark.journey("Deploy & health checks")
def test_debug_switches_are_off_in_production():
    """Fault injection and running checks from the UI are dev tools; production disables them."""
    cm = next(d for d in _kind("ConfigMap") if d["metadata"]["name"] == "readmind-config")
    assert cm["data"].get("DEVOPS_FAULTS_ENABLED") == "false"
    assert cm["data"].get("DEVOPS_ALLOW_RUNS") == "false"
