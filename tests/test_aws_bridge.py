import json
import os
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'native-host'))
import aws_bridge as aws


class ProfileTests(unittest.TestCase):
    @patch.object(aws,'open_sso')
    def test_device_complete_link(self, browser):
        url='https://ap-southeast-1.signin.aws/platform/device?redirect_uri=urn%3Aexample'
        proc=Mock(stdout=[url,'Open '+url+'-complete'])
        proc.wait.return_value=0
        aws.wait_auth(proc,['--use-device-code'],aws.time.monotonic()+2,True)
        browser.assert_called_once_with(url+'-complete')

    @patch.object(aws.webbrowser,'open',return_value=True)
    def test_device_authorization(self, browser):
        url='https://ap-southeast-1.signin.aws/platform/d-123/device'
        proc=Mock(stdout=[url,'TEST-CODE',url+'?user_code=TEST-CODE'])
        proc.wait.return_value=0
        aws.wait_auth(proc,['--use-device-code'],aws.time.monotonic()+2)
        browser.assert_called_once_with(url+'?user_code=TEST-CODE')

    @patch.object(aws.subprocess, 'Popen')
    @patch.object(Path, 'is_file', return_value=True)
    @patch.object(Path, 'mkdir')
    @patch.dict(os.environ, {'LOCALAPPDATA':'local', 'ProgramFiles':'programs'})
    def test_persistent_direct_browser(self, mkdir, is_file, popen):
        for platform in ('win32', 'darwin'):
            with patch.object(sys, 'platform', platform):
                for attempt in (1, 2):
                    aws.open_sso(f'https://example.org/{attempt}')
                    args = popen.call_args.args[0]
                    self.assertNotIn('--incognito', args)
                    self.assertIn('--no-proxy-server', args)
                    base = Path('local') if platform == 'win32' else Path.home() / 'Library/Application Support'
                    self.assertIn('--user-data-dir=' + str(base / 'AISConnector/sso-browser'), args)

    @patch.object(aws, 'open_sso')
    @patch.object(aws.subprocess, 'Popen')
    @patch.dict(os.environ, {'HTTPS_PROXY':'http://localhost:1234'})
    def test_direct(self, popen, open_sso):
        proc = popen.return_value.__enter__.return_value
        url = 'https://oidc.ap-southeast-1.amazonaws.com/authorize?state=example'
        proc.stdout = ['https://invalid.example/authorize?x', url, url]
        proc.wait.return_value = 0
        self.assertEqual(aws.run(['sso','login'], 5, True).returncode, 0)
        open_sso.assert_called_once_with(url)
        self.assertIn('--no-browser',popen.call_args.args[0])
        self.assertNotIn('HTTPS_PROXY',popen.call_args.kwargs['env'])
        self.assertEqual(os.environ['HTTPS_PROXY'],'http://localhost:1234')
        proc.communicate.return_value = ('','')
        aws.run(['sso','login'],5,False)
        self.assertNotIn('--no-browser',popen.call_args.args[0])
        self.assertIsNone(popen.call_args.kwargs['env'])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'config'
        env = patch.dict(os.environ, AWS_CONFIG_FILE=str(self.path))
        env.start()
        self.addCleanup(env.stop)
        self.path.write_text('[default]\nregion = us-west-2', encoding='utf8')
        self.request = dict(action='aws_create', name='team', role='Dev.Test', session='work',
                            account='123456789012', url='https://example.org/start',
                            region='us-east-1', ssoRegion='us-west-2')
        aws.handle(self.request, nullcontext)

    def test_append_and_reuse(self):
        aws.create(dict(self.request, name='second'))
        self.assertEqual(len(aws.profiles(aws.config())), 2)
        self.assertEqual(aws.config()['default']['region'], 'us-west-2')
        self.assertEqual(self.path.read_text().count('[sso-session work]'), 1)

    @patch.object(aws.shutil, 'which', return_value=sys.executable)
    @patch.object(aws, 'cancel_event')
    def test_cancel_process(self, cancel, cli):
        cancel.is_set.side_effect = [False, True]
        with self.assertRaisesRegex(ValueError, '取消'):
            aws.run(['-c', 'import time; time.sleep(10)'], 5)

    def test_reject_conflict_and_injection(self):
        before = self.path.read_bytes()
        for fields in [{}, dict(name='other', ssoRegion='eu-west-1'), dict(name='new\n[bad]'),
                       dict(name='new', role='role\ncredential_process = bad')]:
            with self.assertRaises(ValueError):
                aws.create(dict(self.request, **fields))
        self.assertEqual(before, self.path.read_bytes())

    def test_powershell_home_quotes(self):
        profile = aws.profiles(aws.config())[0]
        args = aws.terminal_args(profile,dict(kind='pod',target='i-12345678',pod='worker-1',
            cluster='train',space='team',container='node',home='/mnt/fsx-payment/home/fuhui'))
        script = aws.powershell_command(args)
        self.assertNotIn('"',script)
        self.assertIn("command=''kubectl --context",script)
        self.assertIn(r"/bin/bash -c \''cd -- /mnt/fsx-payment/home/fuhui && exec /bin/bash\''",script)

    def test_terminal_commands(self):
        profile = aws.profiles(aws.config())[0]
        req = dict(kind='bastion', target='i-12345678')
        args = aws.terminal_args(profile, req)
        self.assertEqual(args, ['ssm','start-session','--profile','team','--region','us-east-1','--target','i-12345678'])
        req.update(kind='pod', pod='worker-1', cluster='train', space='team', container='node')
        args = aws.terminal_args(profile, req)
        self.assertIn('AWS-StartInteractiveCommand', args)
        self.assertEqual(args[-1], 'command=kubectl --context arn:aws:eks:us-east-1:123456789012:cluster/train -n team exec -it worker-1 -c node -- /bin/bash')
        for key in req:
            with self.assertRaises(ValueError):
                aws.terminal_args(profile, dict(req, **{key:'test; whoami'}))

    @patch.object(aws.sys, 'platform', 'darwin')
    @patch.object(aws, 'cli_path', return_value="/Applications/AWS CLI/bin/aws")
    @patch.object(aws.subprocess, 'run')
    def test_terminal_mac(self, run, cli):
        run.return_value = Mock(returncode=0)
        profile = aws.profiles(aws.config())[0]
        req = dict(kind='bastion', target='i-12345678')
        for kind in ['bastion','pod']:
            req.update(kind=kind, pod='worker-1', cluster='train', space='team', container='node')
            self.assertTrue(aws.open_terminal(profile, req)['started'])
            argv = run.call_args.args[0]
            self.assertEqual(argv[:3], ['/usr/bin/osascript','-e',aws.MAC_TERMINAL])
            self.assertEqual(aws.shlex.split(argv[3])[2:], [cli.return_value, *aws.terminal_args(profile,req)])
        run.return_value = Mock(returncode=1,stderr='error -1743')
        with self.assertRaisesRegex(ValueError,'自动化'):
            aws.open_terminal(profile, req)
        run.side_effect = aws.subprocess.TimeoutExpired('osascript', 60)
        with self.assertRaisesRegex(ValueError,'超时'):
            aws.open_terminal(profile, req)

    @unittest.skipUnless(os.name == 'nt', 'Windows')
    @patch.object(aws.subprocess, 'Popen')
    def test_terminal_windows(self, popen):
        profile = aws.profiles(aws.config())[0]
        aws.open_terminal(profile, dict(kind='bastion',target='i-12345678'))
        argv = popen.call_args.args[0]
        self.assertTrue(argv[0].endswith('powershell.exe'))
        self.assertEqual(argv[1:5], ['-NoLogo','-NoProfile','-NoExit','-Command'])
        self.assertEqual(popen.call_args.kwargs['creationflags'],aws.subprocess.CREATE_NEW_CONSOLE)
        with patch.object(aws,'find_tabby',return_value='Tabby.exe'):
            aws.open_terminal(profile,dict(kind='bastion',target='i-12345678',terminal='tabby'))
        tabby=popen.call_args.args[0]
        self.assertEqual(tabby[:3],['Tabby.exe','run',argv[0]])
        self.assertEqual(tabby[-1],argv[-1])
        with patch.object(aws,'find_tabby',return_value='Tabby.exe'):
            aws.open_terminal(profile,dict(kind='pod',target='i-12345678',terminal='tabby',
                                          cluster='train',space='team',container='node',pod='worker-1'))
        command = popen.call_args.args[0][-1]
        self.assertTrue(command.startswith("$Host.UI.RawUI.WindowTitle = 'AWS Pod'; "))
        self.assertIn('kubectl --context',command)

    @patch.object(aws.secrets, 'token_hex', return_value='probe')
    @patch.object(aws, 'run')
    def test_pod_home(self, run, token):
        req = dict(action='aws_home',name='team',target='i-12345678',pod='worker-1',
                   cluster='train',space='team',container='node',home='/data folder')
        for marker, expected in [('probe_OK',True),('probe_BAD',False)]:
            run.return_value = Mock(stdout=marker)
            self.assertEqual(aws.handle(req,nullcontext)['valid'],expected)
        command=run.call_args.args[0][-1]
        self.assertIn('exec worker-1',command)
        self.assertIn(r'/data\ folder',command)
        run.return_value = Mock(stdout='unreachable')
        with self.assertRaises(ValueError):
            aws.handle(req,nullcontext)
        for path in ['relative','/tmp;whoami','/$(id)']:
            with self.assertRaises(ValueError):
                aws.handle(dict(req,home=path),nullcontext)

    @patch.object(aws, 'run')
    def test_status(self, run):
        def check(action='aws_check'):
            return aws.handle(dict(name='team', action=action), nullcontext)['status']
        identity = dict(Account='123456789012', Arn='arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Dev.Test_abcdef/user')
        run.return_value = Mock(returncode=0, stdout=json.dumps(identity))
        self.assertIn('已登录', check('aws_login'))
        self.assertEqual(run.call_args_list[0].args[0][:2], ['sso','login'])
        self.assertEqual(run.call_args_list[1].args[0][:2], ['sts','get-caller-identity'])
        run.return_value.stdout = json.dumps(dict(identity, Arn=identity['Arn'].replace('Dev','Admin')))
        self.assertIn('不匹配', check())
        run.return_value = Mock(returncode=1, stderr='token expired')
        self.assertIn('过期', check())
        run.return_value.stderr = 'endpoint connection failure'
        self.assertIn('网络', check())
