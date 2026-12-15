"""Build or verify the immutable offline corpus and active rule registry."""

from pavement_knowledge.audits.manifest_guard import verify_all_protected_manifests
from pavement_knowledge.knowledge_v3 import ROOT, encode
from pavement_knowledge.knowledge_v3.normative_snapshot_v3 import build_snapshot_v3
from pavement_knowledge.knowledge_v3.rule_registry_v3 import REGISTRY, compile_registry_v3, load_registry_v3


def guard():
    checks = verify_all_protected_manifests(ROOT)
    if not checks["all_intact"]:
        raise RuntimeError(checks)
    return len(checks["manifests"])


def main():
    guard()
    try:
        manifest = build_snapshot_v3()
        registry = compile_registry_v3()
        path = ROOT / REGISTRY
        if not path.exists():
            with path.open("x", encoding="utf-8") as stream:
                stream.write(encode(registry) + "\n")
        if load_registry_v3() != registry:
            raise FileExistsError("Immutable registry differs from compiled rules")
    finally:
        seals = guard()
    print(encode(dict(snapshot_id=manifest["snapshot_id"], counts=manifest["counts"],
                      parity=manifest["content_parity"], registry=registry["counts"],
                      protected_manifests_intact=seals)))


if __name__ == "__main__":
    main()
