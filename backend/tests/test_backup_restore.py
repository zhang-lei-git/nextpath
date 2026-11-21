import importlib.util
import sqlite3
import tarfile
from pathlib import Path


def test_backup_restores_database_uploads_and_model_artifacts(tmp_path):
    spec=importlib.util.spec_from_file_location('backup_nextpath',Path(__file__).parents[1]/'scripts/backup_nextpath.py')
    script=importlib.util.module_from_spec(spec);spec.loader.exec_module(script)
    database=tmp_path/'source.db';uploads=tmp_path/'uploads';uploads.mkdir()
    (uploads/'evidence.txt').write_text('原件')
    (uploads/'model-artifacts').mkdir();(uploads/'model-artifacts/source.json').write_text('制品')
    with sqlite3.connect(database) as connection:
        connection.execute('create table reports (id integer, html text)');connection.execute('insert into reports values (1,?)',('历史报告',))
    folder=script.backup(database,uploads,tmp_path/'backups')
    restored=tmp_path/'restored';restored.mkdir()
    with tarfile.open(folder/'uploads.tgz') as archive:archive.extractall(restored,filter='data')
    with sqlite3.connect(folder/'nextpath.db') as connection:
        assert connection.execute('select html from reports').fetchone()[0]=='历史报告'
    assert (restored/'uploads/evidence.txt').read_text()=='原件'
    assert (restored/'uploads/model-artifacts/source.json').read_text()=='制品'
