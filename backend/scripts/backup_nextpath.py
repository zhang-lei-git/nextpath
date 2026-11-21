"""Consistent local backup including evidence, reports' DB state and model artifacts."""
import argparse
import hashlib
import json
import sqlite3
import tarfile
from datetime import datetime,timezone
from pathlib import Path


def backup(database,uploads,destination):
    folder=Path(destination)/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    folder.mkdir(parents=True,exist_ok=False)
    with sqlite3.connect(str(database)) as source,sqlite3.connect(str(folder/'nextpath.db')) as target:
        source.backup(target)
        if target.execute('pragma integrity_check').fetchone()[0]!='ok':raise RuntimeError('Backup integrity check failed')
    with tarfile.open(folder/'uploads.tgz','w:gz') as archive:
        archive.add(str(uploads),arcname='uploads')
    admin_database=Path(database).with_name('admin-portal.db')
    if admin_database.exists():
        with sqlite3.connect(str(admin_database)) as source,sqlite3.connect(str(folder/'admin-portal.db')) as target:
            source.backup(target)
            if target.execute('pragma integrity_check').fetchone()[0]!='ok':raise RuntimeError('Admin backup integrity check failed')
    manifest={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
    (folder/'manifest.json').write_text(json.dumps(manifest,indent=2))
    print(json.dumps({'backup':str(folder),'integrity':'ok','files':list(manifest)}))
    return folder


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--database',required=True);parser.add_argument('--uploads',required=True);parser.add_argument('--destination',required=True)
    args=parser.parse_args();backup(args.database,args.uploads,args.destination)
