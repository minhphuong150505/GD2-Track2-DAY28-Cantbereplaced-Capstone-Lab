"""Hai DAG gọi dịch vụ pipeline qua HTTP. Cần env PIPELINE_TOKEN (và PIPELINE_URL) trong container airflow."""
import os
from datetime import datetime, timedelta
import requests
from airflow import DAG
from airflow.exceptions import AirflowFailException
from airflow.operators.python import PythonOperator, ShortCircuitOperator

URL = os.environ.get("PIPELINE_URL", "http://pipeline:8000")
HDR = {"Authorization": f"Bearer {os.environ.get('PIPELINE_TOKEN', '')}"}

def call(step, run_id=None, **_):
    r = requests.post(f"{URL}/steps/{step}", json={"airflow_run_id": run_id}, headers=HDR, timeout=300)
    if r.status_code == 422:                       # vi phạm contract: fail NGAY, không retry
        raise AirflowFailException(f"contract violation ở {step}: {r.text[:500]}")
    r.raise_for_status()
    return r.json()

def gate(step, run_id=None, **_):
    return bool(call(step, run_id).get("changed"))

default_args = {"retries": 2, "retry_delay": timedelta(seconds=10), "owner": "data"}

with DAG("cdc_lakehouse", start_date=datetime(2026, 1, 1), schedule="* * * * *", catchup=False, max_active_runs=1, is_paused_upon_creation=False,
         default_args=default_args, tags=["day28"]) as cdc:
    t_bronze = ShortCircuitOperator(task_id="cdc_to_bronze", python_callable=gate, op_kwargs={"step": "bronze", "run_id": "{{ run_id }}"})
    t_silver = PythonOperator(task_id="bronze_to_silver", python_callable=call, op_kwargs={"step": "silver", "run_id": "{{ run_id }}"})
    t_contract = PythonOperator(task_id="contract_check", python_callable=call, op_kwargs={"step": "contract", "run_id": "{{ run_id }}"})
    t_gold = PythonOperator(task_id="silver_to_gold", python_callable=call, op_kwargs={"step": "gold", "run_id": "{{ run_id }}"})
    t_pub = PythonOperator(task_id="publish", python_callable=call, op_kwargs={"step": "publish", "run_id": "{{ run_id }}"})
    t_bronze >> t_silver >> t_contract >> t_gold >> t_pub

with DAG("documents_to_qdrant", start_date=datetime(2026, 1, 1), schedule="*/5 * * * *", catchup=False, max_active_runs=1, is_paused_upon_creation=False,
         default_args=default_args, tags=["day28"]) as docs:
    d1 = ShortCircuitOperator(task_id="docs_bronze", python_callable=gate, op_kwargs={"step": "docs_bronze", "run_id": "{{ run_id }}"})
    d2 = PythonOperator(task_id="docs_silver", python_callable=call, op_kwargs={"step": "docs_silver", "run_id": "{{ run_id }}"})
    d3 = PythonOperator(task_id="docs_contract", python_callable=call, op_kwargs={"step": "docs_contract", "run_id": "{{ run_id }}"})
    d4 = PythonOperator(task_id="docs_embed", python_callable=call, op_kwargs={"step": "docs_embed", "run_id": "{{ run_id }}"})
    d1 >> d2 >> d3 >> d4
