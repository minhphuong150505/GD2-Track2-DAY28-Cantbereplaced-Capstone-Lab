import os

def env(k, d=None):
    return os.environ.get(k, d)

LAKE_URI = env("LAKE_URI", "s3://lake")            # s3://lake hoặc đường dẫn cục bộ (test)
S3_ENDPOINT = env("S3_ENDPOINT", "http://minio:9000")
S3_KEY = env("S3_ACCESS_KEY", "")
S3_SECRET = env("S3_SECRET_KEY", "")
KAFKA = env("KAFKA_BOOTSTRAP", "kafka:9092")
PG_DSN = env("PG_DSN", "")                          # role ingest, db capstone
QDRANT_URL = env("QDRANT_URL", "http://qdrant:6333")
QDRANT_KEY = env("QDRANT_API_KEY", "")
LITELLM_URL = env("LITELLM_URL", "http://litellm:4000")
LITELLM_KEY = env("LITELLM_KEY", "")
PIPELINE_TOKEN = env("PIPELINE_TOKEN", "")
DOCS_PATH = env("DOCS_PATH", "/data/documents.json")
CONTRACT_PATH = env("CONTRACT_PATH", "/srv/app/contract.yaml")
TOPICS = {"accounts": "vin.crm.accounts", "orders": "vin.erp.orders", "credit_requests": "vin.erp.credit_requests"}
ID_RE = {"accounts": r"^C-\d+$", "orders": r"^O-\d+$", "credit_requests": r"^R-\d+$"}
EMBED_DIM = 384
