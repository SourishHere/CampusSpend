"""Optional Amazon S3 and DynamoDB integrations."""
import logging, os
from datetime import datetime, timezone
from uuid import uuid4
log=logging.getLogger(__name__)
def aws_status():
 return {"region":os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION"),"s3_configured":bool(os.getenv("AWS_S3_BUCKET")),"dynamodb_configured":bool(os.getenv("AWS_DDB_TABLE")),"configured":bool(os.getenv("AWS_S3_BUCKET") or os.getenv("AWS_DDB_TABLE")),"note":"Configuration presence only; successful AWS operations verify permissions."}
def log_event(name,details):
 table_name=os.getenv("AWS_DDB_TABLE")
 if not table_name:return False
 try:
  import boto3
  table=boto3.resource("dynamodb",region_name=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION")).Table(table_name)
  table.put_item(Item={"event_id":str(uuid4()),"event_name":name,"created_at":datetime.now(timezone.utc).isoformat(),"details":{k:str(v) for k,v in details.items()}})
  return True
 except Exception:log.exception("DynamoDB event write failed");return False
def upload_csv_backup(month,content):
 bucket=os.getenv("AWS_S3_BUCKET")
 if not bucket:return {"ok":False,"message":"Configure AWS_S3_BUCKET to enable S3 backup."}
 try:
  import boto3
  key="exports/"+month+"/campusspend-"+month+".csv"
  boto3.client("s3",region_name=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION")).put_object(Bucket=bucket,Key=key,Body=content.encode("utf-8-sig"),ContentType="text/csv",ServerSideEncryption="AES256")
  return {"ok":True,"key":key}
 except Exception as e:
  log.exception("S3 upload failed")
  return {"ok":False,"message":"S3 upload failed ("+type(e).__name__+"). Check IAM permissions and bucket region."}
