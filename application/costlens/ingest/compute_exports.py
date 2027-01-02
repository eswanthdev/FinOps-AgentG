"""Read completed Compute Optimizer jobs; never request exports or opt accounts in."""
from .native import RegisteredS3Source, decode_rows
from .sources import DeliveryRef, FileAccessDenied
from ..workflow.storage import digest
from ..store import utc_now


class ComputeOptimizerSource(RegisteredS3Source):
    def __init__(self, registration, s3, optimizer):
        super().__init__(registration, s3)
        self.optimizer = optimizer

    def list_deliveries(self):
        refs, token = [], None
        for _ in range(20):
            response = self.optimizer.describe_recommendation_export_jobs(maxResults=100, **({"nextToken": token} if token else {}))
            for job in response.get("recommendationExportJobs", []):
                destination = job.get("destination", {}).get("s3", {})
                if job.get("status") == "Complete" and destination.get("bucket") == self.config.bucket and destination.get("key", "").startswith(self.config.prefix):
                    refs.append(DeliveryRef(job["jobId"]))
            token = response.get("nextToken")
            if not token:
                return refs
        raise ValueError("Compute Optimizer discovery exceeded its page budget.")

    def snapshot(self, ref):
        jobs = self.optimizer.describe_recommendation_export_jobs(jobIds=[ref.uri], maxResults=1).get("recommendationExportJobs", [])
        if len(jobs) != 1 or jobs[0].get("status") != "Complete":
            raise ValueError("Compute Optimizer export is not complete.")
        job = jobs[0]
        destination = job["destination"]["s3"]
        if destination["bucket"] != self.config.bucket:
            raise FileAccessDenied("Export job references a different bucket.")
        data, obj = self.read_object(destination["key"], self.config.max_bytes)
        _, metadata = self.read_object(destination["metadataKey"], 2_000_000)
        observed = job["lastUpdatedTimestamp"].isoformat()
        if obj["modified"] > observed or metadata["modified"] > observed:
            raise ValueError("Export objects were overwritten after the completed job.")
        rows = decode_rows(destination["key"], data, self.config.max_bytes, self.config.max_rows)
        for item in (obj, metadata):
            head = self.s3.head_object(Bucket=self.config.bucket, Key=item["key"])
            if head["ETag"] != item["etag"] or head.get("VersionId") != item["version_id"]:
                raise ValueError("Export changed while being read.")
        return dict(id=digest([self.config.id, job["jobId"]])[:32], source_id=self.config.id, generation=job["jobId"], period="",
                    manifest=metadata, objects=[obj], rows=rows, source_generated_at=observed, collected_at=utc_now(),
                    observed_start=None, observed_end=observed, completeness="complete", finality="not_applicable", adapter_version="compute-export-job-v1")
