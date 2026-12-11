# S3 Backup & Restore CLI

A small Python CLI I built using `boto3` to automate local folder backups to AWS S3. It compresses a directory into timestamped `.tar.gz` archives, uploads them to a target bucket, keeps only the 3 most recent backups to save storage costs, and lets me restore files with a single flag.

Tested on RHEL 10 with Python 3.12.

## What it does
- **Timestamped backups (`--backup`):** Tars and gzips a local directory with a `YYYYMMDD_HHMMSS` timestamp and uploads it to S3.
- **Auto-pruning:** After a successful upload, it lists existing archives under the configured prefix and deletes older ones beyond the `retention` limit (default: 3). Pruning only runs if the upload succeeds.
- **One-command restore (`--restore`):** Restores the newest backup (`--restore latest`) or a specific filename (`--restore <filename>`) into a target folder.
- **Listing (`--list`):** Prints all available backups in S3 sorted newest-first.
- **External config & logging:** Reads bucket, region, paths, and retention count from `config.yaml` (or JSON). Writes logs to both stdout and `logs/backup.log`, returning standard exit codes (`0`, `1`, `2`, `3`, `99`) so it can be scheduled via `cron`.

## Project structure
s3-backup-project/
├── backup_cli.py         # Main CLI script
├── config.example.yaml   # Sample configuration template
├── requirements.txt      # boto3 and PyYAML dependencies
└── .gitignore

## IAM permissions required
Instead of `AmazonS3FullAccess`, the IAM user/role only needs permissions scoped to the target bucket:
- `s3:ListBucket` on `arn:aws:s3:::<bucket-name>`
- `s3:PutObject`, `s3:GetObject`, and `s3:DeleteObject` on `arn:aws:s3:::<bucket-name>/*`

## Setup
1. Clone the repository:
   git clone https://github.com/kulkarnisarthak05-lang/aws-s3-backup-restore-cli.git
   cd aws-s3-backup-restore-cli

2. Create a virtual environment and install dependencies:
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt

3. Configure AWS credentials and local settings:
   aws configure --profile backup-cli
   cp config.example.yaml config.yaml
   (Edit config.yaml with your bucket name and folder paths)

## Usage
- Run a backup and prune old archives:
  python backup_cli.py --backup

- Check backups currently stored in S3:
  python backup_cli.py --list

- Restore the most recent backup:
  python backup_cli.py --restore latest

- Restore a specific archive to a custom folder:
  python backup_cli.py --restore myapp_20261211_143318.tar.gz --target-dir ~/restored_old

## Known limitations
- Timestamps use 1-second resolution (`%Y%m%d_%H%M%S`), so running two backups within the exact same second will overwrite the earlier archive. Adding microseconds or a short UUID would fix this for high-frequency runs.
