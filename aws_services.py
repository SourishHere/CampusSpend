"""Optional DynamoDB audit logging. Core exchange data remains in persistent SQLite."""
import os,logging
from datetime import datetime,timezone
from uuid import uuid4
log=logging.getLogger(__name__)
def aws_status():
 return {"region":os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION"),"dynamodb_configured":bool(os.getenv("AWS_DDB_TABLE"))}
def log_event(name,details):
 table_name=os.getenv("AWS_DDB_TABLE")
 if not table_name:return False
 try:
  import boto3
  table=boto3.resource("dynamodb",region_name=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION")).Table(table_name)
  table.put_item(Item={"event_id":str(uuid4()),"event_name":name,"created_at":datetime.now(timezone.utc).isoformat(),"details":{k:str(v) for k,v in details.items()}})
  return True
 except Exception:
  log.exception("DynamoDB audit write failed");return False
