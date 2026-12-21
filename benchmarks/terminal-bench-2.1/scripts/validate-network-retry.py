#!/usr/bin/env python3
"""Prepare download caches and select tasks whose real-image checks succeed."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlsplit
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tb21_acp.config import BENCH, download_env, execution_env, load_settings


def verifier_command(task):
    """Install the exact verifier requirements, then print pytest's version."""
    text = (BENCH / 'datasets/tasks' / task / 'tests/test.sh').read_text()
    line = next(line.strip() for line in text.replace('\\\n', ' ').splitlines()
                if line.strip().startswith('uvx '))
    args = shlex.split(line)
    executable = args.index('pytest')
    return shlex.join(args[:executable] + ['pytest', '--version'])


def prepare_cpu_wheels(settings, log):
    """Download the two fixed CPU wheels once and reuse them in every verifier."""
    folder = BENCH / 'cache/cpu-wheels'
    folder.mkdir(parents=True, exist_ok=True)
    for url in settings['cpu_wheels']:
        target = folder / unquote(Path(urlsplit(url).path).name)
        if target.exists() and zipfile.is_zipfile(target):
            log.write('Using CPU wheel cache: ' + target.name + '\n')
            log.flush()
            continue
        partial = target.with_suffix(target.suffix + '.partial')
        command = ['curl', '--fail', '--location', '--retry', '2', '--retry-delay', '3',
                   '--connect-timeout', '20', '--max-time', '600', '--continue-at', '-',
                   '--output', str(partial), url]
        subprocess.run(command, env=execution_env(settings), stdout=log,
                       stderr=subprocess.STDOUT, check=True, timeout=1900)
        if not zipfile.is_zipfile(partial):
            raise RuntimeError('CPU wheel download is incomplete: ' + str(partial))
        partial.replace(target)


def check_task(task, settings, output):
    """Use a disposable task container; persist caches in this benchmark only."""
    import tomllib
    log_path = output / (task + '.log')
    result = {'task': task, 'status': 'failed', 'log': str(log_path)}
    with log_path.open('w') as log:
        try:
            if task == 'mteb-retrieve':
                prepare_cpu_wheels(settings, log)
            spec = tomllib.loads((BENCH / 'datasets/tasks' / task / 'task.toml').read_text())
            image = spec['environment']['docker_image']
            command = [settings['docker_bin'], 'run', '--rm', '--pull', 'never',
                       '--name', 'tb21-retry-preflight-' + task]
            for key, value in download_env(settings, container=True).items():
                command += ['-e', key + '=' + value]
            command += [
                '-e', 'UV_CACHE_DIR=/opt/tb21-cache/uv-cache',
                '-e', 'UV_PYTHON_INSTALL_DIR=/opt/tb21-cache/verifier-python',
                '-e', 'UV_HTTP_TIMEOUT=45',
                '-v', str(BENCH / 'scripts') + ':/opt/tb21/scripts:ro',
                '-v', str(BENCH / 'scripts/uvx') + ':/opt/tb21/bin/uvx:ro',
                '-v', str(BENCH / 'cache') + ':/opt/tb21-cache',
                '-v', str(BENCH / 'runtime') + ':' + str(BENCH / 'runtime') + ':ro',
                '-v', settings['uv'] + ':/usr/local/bin/uv:ro',
            ]
            script = '''set -e
export PATH=/opt/tb21/bin:/usr/local/bin:$PATH
sh /opt/tb21/scripts/setup-container-sources.sh
apt-get -o Acquire::Retries=2 -o Acquire::http::Timeout=45 -o Acquire::https::Timeout=45 -o APT::Update::Error-Mode=any update
apt-get install -y --no-install-recommends curl'''
            if task == 'qemu-alpine-ssh':
                script += ' sshpass'
            script += '\nsource /opt/tb21/scripts/verifier-bootstrap.sh\n'
            if task == 'mteb-retrieve':
                script += 'export UV_CONSTRAINT=/opt/tb21/scripts/mteb-verifier-constraints.txt\n'
            # Test both system package access and the task's native uvx requirements.
            script += verifier_command(task) + '\n'
            script += "curl -fsS https://pypi.tuna.tsinghua.edu.cn/simple/pytest/ -o /tmp/tb21-index\n"
            command += ['--entrypoint', 'bash', image, '-c', script]
            print('CHECK', task, flush=True)
            process = subprocess.run(command, env=execution_env(settings), stdout=log,
                                     stderr=subprocess.STDOUT, timeout=1200)
            result.update(exit_code=process.returncode,
                          status='passed' if process.returncode == 0 else 'failed')
        except (subprocess.SubprocessError, RuntimeError, ValueError) as error:
            result['error'] = str(error)
            log.write('\n' + str(error) + '\n')
            # Remove only the temporary check container after a process timeout.
            if isinstance(error, subprocess.TimeoutExpired):
                subprocess.run([settings['docker_bin'], 'rm', '-f',
                                'tb21-retry-preflight-' + task], env=execution_env(settings),
                               stdout=log, stderr=subprocess.STDOUT)
    (output / (task + '-result.json')).write_text(json.dumps(result, indent=2) + '\n')
    print('CHECK_RESULT', json.dumps(result), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tasks-file', type=Path, required=True)
    args = parser.parse_args()
    tasks = [line.strip() for line in args.tasks_file.read_text().splitlines() if line.strip()]
    settings = load_settings()
    # The host has validated TUNA's TLS chain; reuse its CA roots in slim images.
    ca_bundle = BENCH / 'cache/ca-certificates.crt'
    ca_bundle.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile('/etc/ssl/certs/ca-certificates.crt', ca_bundle)
    stamp = datetime.datetime.now(datetime.UTC).strftime('%Y%m%dT%H%M%SZ')
    output = BENCH / 'output' / ('network-retry6-preflight-' + stamp)
    output.mkdir()
    print('PREFLIGHT_OUTPUT', output, flush=True)
    results = {}
    # Independent task containers share only completed package-download caches.
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = {pool.submit(check_task, task, settings, output): task for task in tasks}
        for future in as_completed(pending):
            result = future.result()
            results[result['task']] = result
    passed = [task for task in tasks if results[task]['status'] == 'passed']
    passed_file = args.tasks_file.with_suffix('.passed.tasks')
    passed_file.write_text(''.join(task + '\n' for task in passed))
    (output / 'result.json').write_text(json.dumps({
        'selected': tasks, 'passed': passed,
        'failed': [task for task in tasks if task not in passed],
        'results': [results[task] for task in tasks],
        'passed_tasks_file': str(passed_file),
    }, indent=2) + '\n')
    print('PASSED_TASKS_FILE', passed_file, flush=True)
    print('READY', len(passed), '/', len(tasks), flush=True)
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
