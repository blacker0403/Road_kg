"""Agent V5. Importing this package opens no databases or network clients."""
from .config_v5 import CONFIG, CORPUS, EMPTY, MOUNT, ROAD, ROOT, WORKSPACE, RuntimeCapabilities, local_db_path_v5, mounted_database

__all__ = ["CONFIG", "CORPUS", "MOUNT", "EMPTY", "ROAD", "ROOT", "WORKSPACE", "RuntimeCapabilities", "local_db_path_v5", "mounted_database"]
