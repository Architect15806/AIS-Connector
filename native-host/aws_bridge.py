"""AWS CLI SSO profiles. The CLI alone owns the credential cache."""
import configparser
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import secrets
import webbrowser
import tempfile
import sys
import subprocess
import time
import threading
import queue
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


def direct_env():
    env = {k:v for k,v in os.environ.items() if k.lower() not in
           ('http_proxy','https_proxy','all_proxy','no_proxy')}
    env.update(NO_PROXY='*', PYTHONUNBUFFERED='1')
    return env


def open_sso(url):
    if sys.platform == 'darwin':
        roots = [Path('/Applications'), Path.home() / 'Applications']
        paths = [root / 'Google Chrome.app/Contents/MacOS/Google Chrome' for root in roots]
        base = Path.home() / 'Library/Application Support'
    else:
        base = Path(os.environ['LOCALAPPDATA'])
        paths = [Path(os.environ[key]) / 'Google/Chrome/Application/chrome.exe'
                 for key in ('ProgramFiles','ProgramFiles(x86)','LOCALAPPDATA') if key in os.environ]
    chrome = next((path for path in paths if path.is_file()), None)
    if not chrome:
        raise ValueError('未找到 Google Chrome，请取消勾选忽略系统代理后重试。')
    profile = base / 'AISConnector' / 'sso-browser'
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    subprocess.Popen([str(chrome), '--user-data-dir='+str(profile), '--no-proxy-server',
                      '--no-first-run','--no-default-browser-check','--new-window',url],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     env=direct_env(), start_new_session=os.name != 'nt')


def wait_auth(proc, command, deadline, direct=False):
    lines = queue.Queue()
    def read():
        for line in proc.stdout:
            lines.put(line.strip())
        lines.put(None)
    threading.Thread(target=read, daemon=True).start()
    opened = False
    device_url = None
    signin_links = 0
    while True:
        if cancel_event and cancel_event.is_set():
            raise ValueError('已取消登录')
        if time.monotonic() >= deadline:
            raise ValueError('授权超时，请检查直连网络或取消勾选后重试。')
        try:
            line = lines.get(timeout=.2)
        except queue.Empty:
            continue
        if line is None:
            return subprocess.CompletedProcess(command, proc.wait(timeout=max(.1,deadline-time.monotonic())))
        if not opened and '--use-device-code' in command:
            link = re.search(r'https://[a-z0-9-]+\.signin\.aws/[^\s]+',line)
            if link:
                signin_links += 1
                if signin_links == 2:
                    if direct:
                        open_sso(link[0])
                    elif not webbrowser.open(link[0]):
                        raise ValueError('请检查系统默认浏览器。')
                    opened = True
                    continue
            if re.fullmatch(r'https://[a-z0-9-]+\.signin\.aws/[^?\s]*',line):
                device_url = line
            elif device_url and re.fullmatch(r'[A-Z0-9]{4}-[A-Z0-9]{4}',line):
                line = device_url + '?user_code=' + line
        if not opened and '--use-device-code' in command and re.fullmatch(
                r'https://[a-z0-9-]+\.signin\.aws/[^\s]*[?&]user_code=[A-Za-z0-9-]+',line):
            if not webbrowser.open(line):
                raise ValueError('无法打开默认浏览器，请检查系统浏览器设置。')
            opened = True
        if not opened and re.fullmatch(r'https://oidc\.[a-z0-9-]+\.(?:amazonaws\.com(?:\.cn)?|api\.aws)/authorize\?\S+',line):
            open_sso(line)
            opened = True


def run(args, timeout, direct=False):
    cli = cli_path()
    browser = (direct or '--use-device-code' in args) and args[:2] == ['sso','login']
    try:
        command = [str(cli), *args, '--no-cli-pager']
        if browser:
            command.append('--no-browser')
        if args[:2] == ['ssm', 'start-session']:
            # The session plugin can keep inherited pipe handles open after aws exits.
            with tempfile.TemporaryFile() as output:
                proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                                        stderr=subprocess.STDOUT, env=direct_env() if direct else None,
                                        start_new_session=os.name != 'nt',
                                        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    if os.name == 'nt':
                        subprocess.run(['taskkill.exe','/PID',str(proc.pid),'/T','/F'],
                                       capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
                    else:
                        import signal
                        os.killpg(proc.pid,signal.SIGKILL)
                    proc.wait(timeout=3)
                output.seek(0)
                return subprocess.CompletedProcess(command,proc.returncode,output.read().decode('utf8','replace'))
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              env=direct_env() if direct else None,
                              stderr=subprocess.STDOUT if browser else subprocess.PIPE, encoding='utf-8', errors='replace',
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as proc:
            deadline = time.monotonic() + timeout
            try:
                if browser:
                    return wait_auth(proc, command, deadline, direct)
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
        if args[:2] == ['ssm', 'start-session']:
            raise ValueError('Pod 目录验证超时，请检查跳板机连接。') from None
        raise ValueError('浏览器登录超时' if timeout > 30 else 'STS 检测超时，请检查网络。') from None


def terminal_args(profile, request, marker=None):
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
        home = request.get('home','/')
        if not isinstance(home,str) or not re.fullmatch(r'/[\w./ @+~-]{0,1023}',home):
            raise ValueError('请填写绝对目录路径，避免使用特殊符号。')
        flags = '' if marker else '-it '
        cmd = f'kubectl --context {context} -n {space} exec {flags}{pod} -c {container} -- /bin/bash'
        escaped = home.replace(' ', '\\ ')
        if marker:
            script = f'if cd -- {escaped}; then echo {marker}_OK; else echo {marker}_BAD; fi'
            cmd += ' -c ' + shlex.quote(script)
        elif 'home' in request:
            cmd += ' -c ' + shlex.quote('cd -- ' + escaped + ' && exec /bin/bash')
        value = '"' + cmd + '"' if ' -c ' in cmd and '/bin/bash -c ' in cmd else cmd
        args.extend(['--document-name', 'AWS-StartInteractiveCommand', '--parameters', 'command=' + value])
    return args


MAC_TERMINAL = '''on run argv
    set sessionCommand to item 1 of argv
    tell application "Terminal"
        do script sessionCommand
        activate
    end tell
end run'''


def powershell_command(args):
    # Windows PowerShell strips embedded double quotes when invoking aws.exe.
    # Use AWS shorthand single quotes, then quote each argument for PowerShell.
    def quote(value):
        if value.startswith('command="') and value.endswith('"'):
            value = "command='" + value[9:-1].replace("'", "\\'") + "'"
        return "'" + value.replace("'", "''") + "'"
    return '& ' + ' '.join(quote(value) for value in [cli_path(), *args])


def find_tabby(value=''):
    if os.name != 'nt':
        raise ValueError('Tabby 选项仅适用于 Windows。')
    candidates = [Path(value.strip().strip('"'))]
    if not value:
        shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        result = subprocess.run([str(shell), '-NoProfile', '-Command',
            '[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Process Tabby -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Path -First 1'],
            capture_output=True, encoding='utf-8-sig', errors='replace', timeout=8,
            creationflags=subprocess.CREATE_NO_WINDOW)
        candidates = [Path(result.stdout.strip()), Path(os.environ['LOCALAPPDATA']) / 'Programs/Tabby/Tabby.exe',
                      Path(os.environ['ProgramFiles']) / 'Tabby/Tabby.exe', Path(shutil.which('Tabby.exe') or '')]
    for path in candidates:
        if path.is_absolute() and not str(path).startswith('\\') and path.name.lower() == 'tabby.exe' and path.is_file():
            return str(path)
    raise ValueError('未找到 Tabby.exe，请打开 Tabby 后留空自动检测，或填写本地完整路径。')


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
    script = powershell_command(args)
    if request.get('terminal') == 'tabby':
        exe = find_tabby(request.get('tabbyPath',''))
        if request['kind'] == 'pod':
            script = "$Host.UI.RawUI.WindowTitle = 'AWS Pod'; " + script
        subprocess.Popen([exe, 'run', str(shell), '/NoLogo', '/NoProfile', '/NoExit', '/Command', script],
                         cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True)
        return {'started': True}
    subprocess.Popen([str(shell), '-NoLogo', '-NoProfile', '-NoExit', '-Command', script],
                     cwd=Path.home(), close_fds=True, creationflags=subprocess.CREATE_NEW_CONSOLE)
    return {'started': True}


def handle(request, lock):
    action = request['action']
    if action == 'aws_tabby':
        return {'path':find_tabby(request.get('tabbyPath',''))}
    if action == 'aws_create':
        with lock():
            create(request)
    items = profiles(config())
    if action in ('aws_profiles', 'aws_create'):
        return {'profiles': items}
    profile = next((p for p in items if p['name'] == request.get('name')), None)
    if not profile or action not in ('aws_check', 'aws_login', 'aws_terminal', 'aws_home'):
        raise ValueError('找不到对应的 SSO Profile。')
    if action == 'aws_terminal':
        return open_terminal(profile, request)
    if action == 'aws_home':
        marker = secrets.token_hex(12)
        args = terminal_args(profile, dict(request, kind='pod'), marker)
        response = run(args, 25, request.get('direct') is True)
        lines = {line.strip() for line in response.stdout.splitlines()}
        if marker+'_BAD' in lines:
            return {'valid': False}
        if marker+'_OK' in lines:
            return {'valid': True}
        raise ValueError('未收到 Pod 的目录验证结果，请检查 SSM 权限和 Pod 运行状态。')
    flags = ['--profile', profile['name']]
    direct = request.get('direct') is True
    device = ['--use-device-code'] if request.get('device') is True else []
    if action == 'aws_login' and run(['sso', 'login', *flags, *device], 270, direct).returncode:
        raise ValueError('SSO 登录未完成，请检查浏览器授权及 SSO 配置。')
    response = run(['sts', 'get-caller-identity', *flags, '--output', 'json'], 18, direct)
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
