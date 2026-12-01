from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.fusion_evaluation import run_fusion

if __name__ == "__main__":
    run_fusion(find_project_root(), 15)
