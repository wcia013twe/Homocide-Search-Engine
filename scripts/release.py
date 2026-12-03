"""Publish or deploy an exact Git commit using existing host credentials."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
APP_NAME = 'homocide-ai-research'
RENDER_SERVICE = 'srv-dc8gmcmi0phs73cksl7g'
RUNTIME_PATHS = ('app.py', 'app.yaml', 'requirements.txt', '.streamlit', 'research_app', 'hosting', 'sql')


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def stage_databricks(client, destination, commit):
    from databricks.sdk.errors import ResourceAlreadyExists
    from databricks.sdk.service.workspace import ExportFormat, ImportFormat

    archive = git('archive', '--format=tar', commit, '--', *RUNTIME_PATHS)
    with tarfile.open(fileobj=BytesIO(archive)) as artifact:
        files = {member.name: artifact.extractfile(member).read() for member in artifact if member.isfile()}
    for folder in sorted({str(PurePosixPath(name).parent) for name in files}):
        client.workspace.mkdirs(destination + '/' + folder if folder != '.' else destination)

    def upload(item):
        name, content = item
        path = destination + '/' + name
        try:
            client.workspace.upload(path, content, format=ImportFormat.RAW, overwrite=False)
        except ResourceAlreadyExists:
            pass
        remote = client.workspace.download(path, format=ExportFormat.AUTO).read()
        if remote != content:
            raise RuntimeError(f'Databricks release file differs: {path}')

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(upload, files.items()))
    print(f'Verified {len(files)} committed files at {destination}', flush=True)


def deploy_databricks(args, commit):
    from databricks.sdk import WorkspaceClient
    from databricks.sdk.service.apps import AppDeployment, AppDeploymentMode
    from databricks.sdk.service.jobs import JobSettings

    client = WorkspaceClient(profile=args.profile)
    app = client.apps.get(APP_NAME)
    destination = f'{args.workspace_root.rstrip("/")}/{commit}'
    stage_databricks(client, destination, commit)
    if args.target == 'databricks':
        deployment = client.apps.deploy(
            APP_NAME, AppDeployment(source_code_path=destination, mode=AppDeploymentMode.SNAPSHOT),
        ).result(timeout=timedelta(minutes=20))
        if deployment.status.state.value != 'SUCCEEDED':
            raise RuntimeError(f'Databricks app deployment ended with {deployment.status.state.value}.')
        print(f'Databricks app deployment {deployment.deployment_id}: {deployment.status.state.value}')
        return

    worker_id = int(next(resource.job.id for resource in app.resources if resource.name == 'research_worker'))
    settings = client.jobs.get(worker_id).settings
    task = next(task for task in settings.tasks if task.task_key == 'drain_commands')
    environment = next(env for env in settings.environments if env.environment_key == task.environment_key)
    previous = task.spark_python_task.python_file.removesuffix('/hosting/run_worker.py')
    old_requirements = f'-r {previous}/hosting/requirements.txt'
    if old_requirements not in environment.spec.dependencies:
        raise RuntimeError('Worker dependencies do not use the expected release path.')
    task.spark_python_task.python_file = f'{destination}/hosting/run_worker.py'
    environment.spec.dependencies = [
        f'-r {destination}/hosting/requirements.txt' if value == old_requirements else value
        for value in environment.spec.dependencies
    ]
    client.jobs.update(worker_id, new_settings=JobSettings(tasks=[task], environments=[environment]))
    deployed = client.jobs.get(worker_id).settings
    actual = next(item.spark_python_task.python_file for item in deployed.tasks if item.task_key == task.task_key)
    if actual != task.spark_python_task.python_file:
        raise RuntimeError('Databricks worker did not retain the new entry point.')
    print(f'Databricks worker updated: {worker_id} at {destination}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', choices=('github', 'render', 'databricks', 'databricks-worker'))
    parser.add_argument('--ref', default='HEAD')
    parser.add_argument('--branch', default='main', help='GitHub branch to update')
    parser.add_argument('--render-service', default=RENDER_SERVICE)
    parser.add_argument('--health-url', default='https://homicide-research.onrender.com/_stcore/health')
    parser.add_argument('--profile', default='pc')
    parser.add_argument('--workspace-root', help='Existing Databricks workspace directory for versioned releases')
    args = parser.parse_args()
    if args.target.startswith('databricks') and not args.workspace_root:
        parser.error('--workspace-root is required for Databricks')
    commit = git('rev-parse', '--verify', '--end-of-options', f'{args.ref}^{{commit}}').decode().strip()
    print(f'{args.target}: {commit}', flush=True)
    if args.target == 'github':
        subprocess.run(['git', 'push', 'origin', f'{commit}:refs/heads/{args.branch}'], cwd=ROOT, check=True)
    elif args.target == 'render':
        subprocess.run(['render', 'deploys', 'create', args.render_service, '--commit', commit,
                        '--wait', '--confirm', '--output', 'text'], cwd=ROOT, check=True)
        with urlopen(args.health_url, timeout=60) as response:
            print(f'Render health check returned HTTP {response.status}.')
    else:
        deploy_databricks(args, commit)


if __name__ == '__main__':
    main()
