#!/usr/bin/env python3
"""S3 BACKUP & Restore CLI: timestamped, auto-pruned, config-drive."""

import argparse
import json
import logging
import os
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

import boto3
import yaml
from botocore.exceptions import  ClientError, NoCredentialsError, ProfileNotFound 

BASE_DIR =  Path(__file__).resolve().parent
DEFAULT_CONFIG = BASE_DIR /"config.yaml"
log = logging.getLogger("s3backup")

REQUIRED_KEYS =  [
    ("aws", "bucket"), ("aws", "region"), ("aws", "prefix"),
    ("backup", "source_dir"), ("backup", "archive_name"), ("backup", "retention"),
    ("restore", "target_dir"),
]

def expand(path_str):
    """Turn '~/test_data' inot '/home/user/test_data'."""
    return Path(os.path.expanduser(str(path_str)))

def load_config(config_path):
    path = Path(config_path)
    if not path.is_file():
       raise FileNotFoundError(f"Config file not found: {path}")
    with path.open() as f:
         cfg = json.load(f) if path.suffix == ".json" else yaml.safe_load(f)

    for section, key in REQUIRED_KEYS:
        if key not in (cfg.get(section) or {}):
           raise ValueError(f"Missing '{key}' under '{section}' in {path}")

    if int(cfg["backup"]["retention"]) < 1:
        raise ValueError("retention must be >= 1 (0 would delete every backup)")

    cfg["aws"]["prefix"] = cfg["aws"]["prefix"].rstrip("/") + "/"
    return cfg 

def setup_logging(log_file, level="INFO"):
    log_path = expand(log_file)
    if not log_path.is_absolute():
        log_path = BASE_DIR / log_path
    log_path.parent.mkdir(parents=True, exist_ok=True)

    log.setLevel(getattr(logging, level.upper(), logging.INFO))
    if log.handlers:          # avoid duplicate lines if called twice
        return

    fmt = logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s")

    file_handler = logging.FileHandler(log_path)
    file_handler.setFormatter(fmt)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)

    log.addHandler(file_handler)
    log.addHandler(console_handler)


def explain_client_error(err):
    """Translate AWS error codes into human-friendly messages."""
    code = err.response["Error"]["Code"]
    hints = {
        "NoSuchBucket": "Bucket does not exist. Check 'bucket' name in config.yaml.",
        "AccessDenied": "IAM policy blocks this action. Check the policy and bucket ARN.",
        "403": "Forbidden. Usually a missing IAM permission (e.g. s3:ListBucket).",
        "NoSuchKey": "That backup file does not exist in S3.",
        "404": "Object not found in S3.",
        "InvalidAccessKeyId": "Access key is wrong or deleted. Re-run aws configure.",
        "SignatureDoesNotMatch": "Secret key is wrong, or system clock is off.",
        "ExpiredToken": "Temporary credentials expired.",
    }
    return f"{code}: {hints.get(code, err.response['Error'].get('Message', 'Unknown AWS error'))}"

    err.response["Error"]["Code"]      # e.g. "NoSuchBucket"
    err.response["Error"]["Message"]   # human-readable text

def get_s3_client(cfg):
    session = boto3.Session(
        profile_name=cfg["aws"].get("profile"),
        region_name=cfg["aws"]["region"],
    )
    return session.client("s3")


def create_archive(source_dir, archive_name, work_dir):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{archive_name}_{timestamp}.tar.gz"
    archive_path = Path(work_dir) / filename

    log.info("Compressing %s -> %s", source_dir, filename)
    with tarfile.open(archive_path, "w:gz") as tar:
        tar.add(source_dir, arcname=source_dir.name)
    return archive_path


def run_backup(s3, cfg):
    source = expand(cfg["backup"]["source_dir"])
    if not source.is_dir():
        raise FileNotFoundError(f"Source directory not found: {source}")

    bucket = cfg["aws"]["bucket"]
    prefix = cfg["aws"]["prefix"]

    with tempfile.TemporaryDirectory() as tmp:
        archive = create_archive(source, cfg["backup"]["archive_name"], tmp)
        size_kb = archive.stat().st_size / 1024
        key = f"{prefix}{archive.name}"

        log.info("Uploading %s (%.1f KB) to s3://%s/%s", archive.name, size_kb, bucket, key)
        s3.upload_file(str(archive), bucket, key)
        log.info("Upload complete")

    prune_backups(s3, cfg)    # only reached if the upload succeeded

def list_backups(s3, cfg):
    """Return backup keys, newest first."""
    bucket = cfg["aws"]["bucket"]
    search_prefix = f'{cfg["aws"]["prefix"]}{cfg["backup"]["archive_name"]}_'

    keys = []
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=search_prefix):
        for obj in page.get("Contents", []):
            if obj["Key"].endswith(".tar.gz"):
                keys.append(obj["Key"])

    keys.sort(reverse=True)
    return keys


def prune_backups(s3, cfg):
    keep = int(cfg["backup"]["retention"])
    bucket = cfg["aws"]["bucket"]

    backups = list_backups(s3, cfg)
    log.info("Found %d backup(s); retention policy keeps %d", len(backups), keep)

    to_delete = backups[keep:]
    if not to_delete:
        log.info("Nothing to prune")
        return

    for key in to_delete:
        s3.delete_object(Bucket=bucket, Key=key)
        log.info("Pruned old backup: %s", key)

def restore_backup(s3, cfg, target, target_dir=None):
    bucket = cfg["aws"]["bucket"]
    prefix = cfg["aws"]["prefix"]

    if target == "latest":
        backups = list_backups(s3, cfg)
        if not backups:
            raise FileNotFoundError("No backups found in S3 to restore")
        key = backups[0]
    else:
        key = target if target.startswith(prefix) else f"{prefix}{target}"
        s3.head_object(Bucket=bucket, Key=key)    # raises ClientError if missing

    dest = expand(target_dir or cfg["restore"]["target_dir"])
    dest.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        local_file = Path(tmp) / Path(key).name
        log.info("Downloading s3://%s/%s", bucket, key)
        s3.download_file(bucket, key, str(local_file))

        log.info("Extracting to %s", dest)
        with tarfile.open(local_file, "r:gz") as tar:
            tar.extractall(path=dest, filter="data")

    log.info("Restore complete: %s -> %s", key, dest)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="backup_cli.py",
        description="Backup a local folder to S3 and restore it with one command.",
        epilog="Examples:\n  ./backup_cli.py --backup\n  ./backup_cli.py --restore latest",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--backup", action="store_true",
                        help="Create a timestamped backup and prune old ones")
    action.add_argument("--restore", metavar="TARGET",
                        help="Restore 'latest' or a specific backup filename")
    action.add_argument("--list", action="store_true",
                        help="List backups currently in S3")

    parser.add_argument("--config", default=str(DEFAULT_CONFIG),
                        help="Path to config file (default: config.yaml)")
    parser.add_argument("--target-dir",
                        help="Override restore directory from config")
    return parser

def main():
    args = build_parser().parse_args()

    try:
        cfg = load_config(args.config)
        setup_logging(cfg.get("logging", {}).get("file", "logs/backup.log"),
                      cfg.get("logging", {}).get("level", "INFO"))
        s3 = get_s3_client(cfg)

        if args.backup:
            run_backup(s3, cfg)
        elif args.restore:
            restore_backup(s3, cfg, args.restore, args.target_dir)
        elif args.list:
            for i, key in enumerate(list_backups(s3, cfg), start=1):
                print(f"{i}. {key}")

    except ClientError as e:
        log.error("AWS error: %s", explain_client_error(e))
        sys.exit(2)
    except (NoCredentialsError, ProfileNotFound) as e:
        log.error("Credentials problem: %s. Run: aws configure --profile backup-cli", e)
        sys.exit(3)
    except (FileNotFoundError, ValueError) as e:
        log.error("%s", e)
        sys.exit(1)
    except Exception:
        log.exception("Unexpected failure")
        sys.exit(99)


if __name__ == "__main__":
    main()
