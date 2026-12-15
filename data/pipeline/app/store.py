"""Lưu trữ: bảng Delta + file JSON trên MinIO (hoặc thư mục cục bộ khi test)."""
import json, os, threading
import pyarrow as pa
from deltalake import DeltaTable, write_deltalake
from . import config as C

def is_s3():
    return C.LAKE_URI.startswith("s3://")

def opts():
    if not is_s3():
        return None
    return {"AWS_ENDPOINT_URL": C.S3_ENDPOINT, "AWS_ACCESS_KEY_ID": C.S3_KEY, "AWS_SECRET_ACCESS_KEY": C.S3_SECRET,
            "AWS_REGION": "us-east-1", "AWS_ALLOW_HTTP": "true", "AWS_S3_ALLOW_UNSAFE_RENAME": "true"}

def uri(path):
    return f"{C.LAKE_URI.rstrip('/')}/{path}"

def exists(path):
    try:
        DeltaTable(uri(path), storage_options=opts()); return True
    except Exception:
        return False

def read(path):
    """Trả pa.Table hoặc None nếu bảng chưa có."""
    if not exists(path):
        return None
    return DeltaTable(uri(path), storage_options=opts()).to_pyarrow_table()

_CACHE = {}          # path -> (version, pa.Table); bảng Delta bất biến theo version nên cache theo version là an toàn
_CACHE_LOCK = threading.Lock()

def read_cached(path):
    """Trả (version, pa.Table), hoặc (-1, None) nếu chưa có bảng. Chỉ đọc lại dữ liệu khi version Delta đổi,
    nên API đọc không phải kéo cả bảng từ S3 mỗi request; version trả về luôn là của đúng bảng đã trả."""
    try:
        dt = DeltaTable(uri(path), storage_options=opts())
    except Exception:
        return -1, None
    v = dt.version()
    with _CACHE_LOCK:
        hit = _CACHE.get(path)
        if hit and hit[0] == v:
            return hit
    t = dt.to_pyarrow_table()
    with _CACHE_LOCK:
        _CACHE[path] = (v, t)
    return v, t

def version(path):
    return DeltaTable(uri(path), storage_options=opts()).version() if exists(path) else -1

def append(path, table):
    write_deltalake(uri(path), table, mode="append", storage_options=opts())

def overwrite(path, table):
    if table.num_rows == 0:                      # Delta không ghi được lô rỗng
        if exists(path):
            DeltaTable(uri(path), storage_options=opts()).delete()
        else:
            DeltaTable.create(uri(path), table.schema, storage_options=opts())
        return version(path)
    write_deltalake(uri(path), table, mode="overwrite", schema_mode="overwrite", storage_options=opts())
    return version(path)

def _s3():
    import boto3
    return boto3.client("s3", endpoint_url=C.S3_ENDPOINT, aws_access_key_id=C.S3_KEY, aws_secret_access_key=C.S3_SECRET, region_name="us-east-1")

def put_json(path, obj):
    data = json.dumps(obj, ensure_ascii=False, indent=2).encode()
    if is_s3():
        _s3().put_object(Bucket=C.LAKE_URI[5:].split("/")[0], Key=path, Body=data, ContentType="application/json")
    else:
        p = os.path.join(C.LAKE_URI, path); os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(data)

def get_json(path):
    try:
        if is_s3():
            return json.loads(_s3().get_object(Bucket=C.LAKE_URI[5:].split("/")[0], Key=path)["Body"].read())
        return json.load(open(os.path.join(C.LAKE_URI, path)))
    except Exception:
        return None

def list_json(prefix, limit=50):
    if is_s3():
        r = _s3().list_objects_v2(Bucket=C.LAKE_URI[5:].split("/")[0], Prefix=prefix)
        keys = sorted((o["Key"] for o in r.get("Contents", [])), reverse=True)[:limit]
    else:
        base = os.path.join(C.LAKE_URI, prefix); keys = []
        for d, _, fs in os.walk(base):
            keys += [os.path.relpath(os.path.join(d, f), C.LAKE_URI) for f in fs]
        keys = sorted(keys, reverse=True)[:limit]
    return [get_json(k) for k in keys]
