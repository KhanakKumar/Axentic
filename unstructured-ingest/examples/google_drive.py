import os
from pathlib import Path

from unstructured_ingest.interfaces import ProcessorConfig
from unstructured_ingest.pipeline.pipeline import Pipeline
from unstructured_ingest.processes.chunker import ChunkerConfig
from unstructured_ingest.processes.connectors.google_drive import (
    CONNECTOR_TYPE,
    GoogleDriveAccessConfig,
    GoogleDriveConnectionConfig,
    GoogleDriveDownloaderConfig,
    GoogleDriveIndexerConfig,
)
from unstructured_ingest.processes.connectors.local import (
    LocalUploaderConfig,
)
from unstructured_ingest.processes.partitioner import PartitionerConfig

base_path = Path(__file__).parent.parent
work_dir = base_path / "tmp_ingest" / "google_drive"
output_path = Path(
    os.environ.get(
        "RAG_DATA_PATH",
        str(base_path.parent / "RAG-for-Documentation" / "data"),
    )
)
service_key = os.environ.get("GOOGLE_DRIVE_SERVICE_KEY")
service_key_path = os.environ.get("GOOGLE_DRIVE_SERVICE_ACCOUNT_KEY_PATH")
if not service_key_path and service_key and not service_key.lstrip().startswith("{"):
    candidate = Path(service_key)
    if candidate.is_file():
        service_key_path = str(candidate)
        service_key = None


if __name__ == "__main__":
    Pipeline.from_configs(
        context=ProcessorConfig(work_dir=str(work_dir.resolve()), verbose=True),
        # You'll need to set GOOGLE_DRIVE_SERVICE_KEY and GOOGLE_DRIVE_DRIVE_ID
        # environment variable to run this example
        source_connection_config=GoogleDriveConnectionConfig(
            access_config=GoogleDriveAccessConfig(
                service_account_key=service_key,
                service_account_key_path=service_key_path,
            ),
            drive_id=os.environ.get("GOOGLE_DRIVE_DRIVE_ID"),
        ),
        indexer_config=GoogleDriveIndexerConfig(
            recursive=True,
            state_file=base_path.resolve() / "page_token.json",
        ),
        downloader_config=GoogleDriveDownloaderConfig(),
        partitioner_config=PartitionerConfig(
            strategy="hi_res",
            encoding="utf-8",
            additional_partition_args={
                "extract_image_block_types": ["Image", "Table"],
                "extract_image_block_output_dir": r"C:/Users/Khanak Kumar/Documents/Projects/Axentic AI unstructured/unstructured-ingest/extracted_images",
                "extract_image_block_to_payload": False
            }
        ),
        chunker_config=ChunkerConfig(
            chunking_strategy="by_title",
            chunk_max_characters=1500,
            chunk_new_after_n_chars=1000,
            chunk_combine_text_under_n_chars=300,
            chunk_multipage_sections=True
        ),
        uploader_config=LocalUploaderConfig(
            output_dir=str(output_path),
            one_file_per_chunk=True,
        ),
    ).run()
