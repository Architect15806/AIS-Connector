"""AWS CLI SSO profiles. The CLI alone owns the credential cache."""
import configparser
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import sys
import subprocess
import time
from urllib.parse import urlsplit


def config_path():
    return Path(os.environ.get('AWS_CONFIG_FILE', '~/.aws/config')).expanduser()


def config():
    parser = configparser.RawConfigParser()
    if config_path().exists():
        try:
            with config_path().open(encoding='utf-8-sig') as stream:
                parser.read_file(stream)
        except (configparser.Error, UnicodeError):
            raise ValueError('无法解析 AWS 配置，请检查文件格式和编码。') from None
    return parser


def valid(value, pattern):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError('AWS 配置格式有误，请检查名称、区域和账号。')
    return value


NAME = r'[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}'
REGION = r'[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+'
ROLE = r'[a-zA-Z0-9+=,.@_-]{1,128}'


def profiles(parser):
    result = []
    for section in parser.sections():
        if not section.startswith('profile ') and section != 'default':
            continue
        name = section.partition(' ')[2] or 'default'
        p = parser[section]
        account, role = p.get('sso_account_id', ''), p.get('sso_role_name', '')
        region = p.get('region', 'us-east-1')
        if not (p.get('sso_session') or p.get('sso_start_url')):
            continue
        if all(re.fullmatch(pattern, value) for pattern, value in
               [(NAME, name), (ROLE, role), (r'[0-9]{12}', account), (REGION, region)]):
            result.append(dict(name=name, account=account, role=role, region=region))
    return result


def create(request):
    name = valid(request['name'], NAME)
    session = valid(request['session'], NAME)
    role = valid(request['role'], ROLE)
    account = valid(request['account'], r'[0-9]{12}')
    region = valid(request['region'], REGION)
    sso = valid(request['ssoRegion'], REGION)
    url = valid(request['url'], r'https://[A-Za-z0-9.-]+(?:/[A-Za-z0-9_./~-]*)?')
    if not urlsplit(url).hostname or name == 'default':
        raise ValueError('请检查 SSO URL，并使用非 default 的名称。')
    parser = config()
    if parser.has_section('profile ' + name):
        raise ValueError('Profile 已存在，请直接选择或换一个名字。')
    key = 'sso-session ' + session
    block = ''
    if parser.has_section(key):
        existing = parser[key]
        if existing.get('sso_start_url','').rstrip('/') != url.rstrip('/') or existing.get('sso_region') != sso:
            raise ValueError('该 SSO Session 已使用其他地址或区域，请修改 Session 名称。')
    else:
        block = (f'\n[{key}]\nsso_start_url = {url}\nsso_region = {sso}\n'
                 'sso_registration_scopes = sso:account:access\n')
    block += (f'\n[profile {name}]\nsso_session = {session}\nsso_account_id = {account}\n'
              f'sso_role_name = {role}\nregion = {region}\noutput = json\n')
    path = config_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, 'a', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        stream.write(block)


cancel_event = None


def cli_path():
    cli = shutil.which('aws')
    if not cli and os.name == 'nt':
        cli = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Amazon/AWSCLIV2/aws.exe'
    elif not cli and sys.platform == 'darwin':
        cli = shutil.which('aws', path='/usr/local/bin:/opt/homebrew/bin') or '/usr/local/bin/aws'
    elif not cli:
        cli = '/usr/local/bin/aws'
    return str(cli)


def run(args, timeout):
    cli = cli_path()
    try:
        command = [str(cli), *args, '--no-cli-pager']
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, encoding='utf-8', errors='replace',
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as proc:
            deadline = time.monotonic() + timeout
            try:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise ValueError('已取消登录')
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        out, err = proc.communicate(timeout=min(remaining, .2) if cancel_event else remaining)
                        return subprocess.CompletedProcess(command, proc.returncode, out, err)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
    except FileNotFoundError:
        raise ValueError('未找到 AWS CLI v2，请安装后重启 Chrome。') from None
    except subprocess.TimeoutExpired:
        raise ValueError('浏览器登录超时' if timeout > 30 else 'STS 检测超时，请检查网络。') from None


def terminal_args(profile, request):
    target = valid(request.get('target'), r'i-(?:[a-f0-9]{8}|[a-f0-9]{17})')
    kind = valid(request.get('kind'), r'bastion|pod')
    args = ['ssm', 'start-session', '--profile', profile['name'], '--region', profile['region'],
            '--target', target]
    if kind == 'pod':
        cluster = valid(request.get('cluster'), r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}')
        space = valid(request.get('space'), r'[a-z0-9][a-z0-9-]{0,62}')
        container = valid(request.get('container'), r'[a-z0-9][a-z0-9-]{0,62}')
        pod = valid(request.get('pod'), r'[a-z0-9][a-z0-9.-]{0,252}')
        context = f"arn:aws:eks:{profile['region']}:{profile['account']}:cluster/{cluster}"
        cmd = f'kubectl --context {context} -n {space} exec -it {pod} -c {container} -- /bin/bash'
        args.extend(['--document-name', 'AWS-StartInteractiveCommand', '--parameters', 'command=' + cmd])
    return args


MAC_TERMINAL = '''on run argv
    set sessionCommand to item 1 of argv
    tell application "Terminal"
        do script sessionCommand
        activate
    end tell
end run'''


def open_terminal(profile, request):
    args = terminal_args(profile, request)
    if sys.platform == 'darwin':
        # Pass the command as data, never as AppleScript source.
        command = 'env PATH="/usr/local/bin:/opt/homebrew/bin:$PATH" ' + ' '.join(
            shlex.quote(arg) for arg in [cli_path(), *args])
        try:
            result = subprocess.run(['/usr/bin/osascript', '-e', MAC_TERMINAL, command],
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    encoding='utf-8', errors='replace', timeout=60)
        except subprocess.TimeoutExpired:
            raise ValueError('启动 Terminal 超时，请检查自动化授权和已打开的窗口。') from None
        if result.returncode:
            if '-1743' in result.stderr:
                raise ValueError('请在系统设置 → 隐私与安全性 → 自动化中允许控制 Terminal，然后重试。')
            raise ValueError('无法打开 Terminal，请检查终端应用和自动化权限。')
        return {'started': True}
    if os.name != 'nt':
        raise ValueError('仅 Windows 和 macOS 支持一键连接。')
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = '& ' + ' '.join("'" + value.replace("'", "''") + "'" for value in [cli_path(), *args])
    subprocess.Popen([str(shell), '-NoLogo', '-NoProfile', '-NoExit', '-Command', script],
                     cwd=Path.home(), close_fds=True, creationflags=subprocess.CREATE_NEW_CONSOLE)
    return {'started': True}


def handle(request, lock):
    action = request['action']
    if action == 'aws_create':
        with lock():
            create(request)
    items = profiles(config())
    if action in ('aws_profiles', 'aws_create'):
        return {'profiles': items}
    profile = next((p for p in items if p['name'] == request.get('name')), None)
    if not profile or action not in ('aws_check', 'aws_login', 'aws_terminal'):
        raise ValueError('找不到对应的 SSO Profile。')
    if action == 'aws_terminal':
        return open_terminal(profile, request)
    flags = ['--profile', profile['name']]
    if action == 'aws_login' and run(['sso', 'login', *flags], 90).returncode:
        raise ValueError('SSO 登录未完成，请检查浏览器授权及 SSO 配置。')
    response = run(['sts', 'get-caller-identity', *flags, '--output', 'json'], 18)
    if response.returncode:
        err = response.stderr.lower()
        if any(x in err for x in ('expired', 'token does not exist', 'sso login', 'invalid_grant')):
            return {'status': '未登录或凭据已过期'}
        if any(x in err for x in ('timeout', 'endpoint', 'proxy', 'ssl', 'connection')):
            return {'status': '网络异常，暂时无法验证'}
        return {'status': 'STS 验证失败，请检查账号、角色或权限'}
    identity = json.loads(response.stdout)
    role = identity['Arn'].partition(':assumed-role/')[2].partition('/')[0]
    expected = profile['role']
    if identity['Account'] != profile['account'] or not (role == expected or re.fullmatch(
            'AWSReservedSSO_' + re.escape(expected) + '_[a-fA-F0-9]+', role)):
        return {'status': '账号或角色不匹配'}
    return {'status': '已登录 · 身份验证通过', 'authenticated': True}
