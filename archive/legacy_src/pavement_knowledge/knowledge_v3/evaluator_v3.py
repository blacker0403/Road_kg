"""Offline evaluation methods share the HTTP core, including pre-retrieval gates."""

from pavement_knowledge.evaluation.four_module_v2 import METHODS_V2

from .unified_core_v3 import KnowledgeCoreV3, KnowledgeRequestV3


class OfflineEvaluatorV3:
    def __init__(self, core=None):
        self.core = core or KnowledgeCoreV3()

    def execute(self, request, *, method=None):
        if method is not None:
            q = KnowledgeRequestV3.model_validate(request)
            request = q.model_dump() | {"allowed_modules": METHODS_V2[method]}
        return self.core.execute(request)
