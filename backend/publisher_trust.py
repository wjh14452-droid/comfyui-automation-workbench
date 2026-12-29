"""Trust official Velopack feeds using Windows signed file catalogs.

Velopack owns packaging/delta/application; Windows owns signing and verification.
No private keys, homemade signature format, or package extraction engine here.
"""
from pathlib import Path
import json,os,re,subprocess
from .store import FlowError

THUMBPRINT=re.compile(r'[0-9A-F]{40}\Z')


def _pin(value):
    value=(value or '').replace(' ','').upper()
    if not THUMBPRINT.fullmatch(value):
        raise FlowError('PUBLISHER_NOT_CONFIGURED','客户包必须配置发布者证书指纹；不能用校验和冒充生产签名。',422)
    return value


def _paths(feed):
    path=Path(feed).absolute()
    for item in (path,*path.parents):
        if item.is_symlink() or (hasattr(item,'is_junction') and item.is_junction()):
            raise FlowError('FEED_PATH_UNSAFE','发行目录不可经过链接或联接。',422)
    path=path.resolve()
    if not path.is_dir() or not list(path.glob('releases.*.json')) or not list(path.glob('*-full.nupkg')):
        raise FlowError('INVALID_VELOPACK_FEED','需要官方Velopack发行目录（releases清单及完整包）。',422)
    for f in path.rglob('*'):
        if f.is_symlink() or (hasattr(f,'is_junction') and f.is_junction()):
            raise FlowError('FEED_PATH_UNSAFE','发行产物中不能包含链接。',422)
    return path,path.parent/'publisher.cat'


def _powershell(script,feed,catalog,pin):
    if os.name!='nt':raise FlowError('WINDOWS_SIGNING_REQUIRED','客户包的签名目录验证需要Windows。',422)
    env=os.environ.copy();env.update(R52_CATALOG_FEED=str(feed),R52_CATALOG_FILE=str(catalog),R52_CATALOG_PIN=pin)
    exe=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
    result=subprocess.run([str(exe),'-NoProfile','-NonInteractive','-Command',script],env=env,
                          capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=180,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:
        raise FlowError('CATALOG_VERIFICATION_FAILED','Windows签名或目录校验失败，未应用更新。',422)
    try:return json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError,IndexError):raise FlowError('CATALOG_VERIFICATION_FAILED','Windows未返回有效的签名回执。',422)


VERIFY=r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$sig=Get-AuthenticodeSignature -LiteralPath $env:R52_CATALOG_FILE
if($sig.Status.ToString() -ne 'Valid' -or $sig.SignerCertificate.Thumbprint -ne $env:R52_CATALOG_PIN){throw 'Publisher signature mismatch'}
$check=Test-FileCatalog -Path $env:R52_CATALOG_FEED -CatalogFilePath $env:R52_CATALOG_FILE -Detailed
if($check.Status.ToString() -ne 'Valid'){throw 'Feed content mismatch'}
@{verified=$true;signature_status=$sig.Status.ToString();publisher_thumbprint=$sig.SignerCertificate.Thumbprint;content_status=$check.Status.ToString()} | ConvertTo-Json -Compress
'''

SIGN=r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$cert=Get-Item -LiteralPath ('Cert:\CurrentUser\My\'+$env:R52_CATALOG_PIN)
if(-not $cert.HasPrivateKey){throw 'Signing private key unavailable'}
if(Test-Path -LiteralPath $env:R52_CATALOG_FILE){throw 'Catalog exists; do not overwrite'}
New-FileCatalog -Path $env:R52_CATALOG_FEED -CatalogFilePath $env:R52_CATALOG_FILE -CatalogVersion 2.0 | Out-Null
$sig=Set-AuthenticodeSignature -LiteralPath $env:R52_CATALOG_FILE -Certificate $cert -HashAlgorithm SHA256 -TimestampServer 'http://timestamp.digicert.com'
if($sig.Status.ToString() -ne 'Valid'){throw 'Catalog signing failed'}
@{signed=$true;publisher_thumbprint=$sig.SignerCertificate.Thumbprint} | ConvertTo-Json -Compress
'''


def verify_feed(feed,trusted_thumbprint=None,allow_unsigned_test=False):
    path,catalog=_paths(feed)
    if allow_unsigned_test:
        return {'verified':False,'trust':'UNSIGNED_ISOLATION_TEST_ONLY','feed':str(path),'customer_deliverable':False}
    pin=_pin(trusted_thumbprint)
    if not catalog.is_file():raise FlowError('SIGNED_CATALOG_REQUIRED','发行根目录缺少发布者签名目录publisher.cat。',422)
    result=_powershell(VERIFY,path,catalog,pin)
    if (result.get('verified') is not True or result.get('publisher_thumbprint')!=pin
            or result.get('signature_status')!='Valid' or result.get('content_status')!='Valid'):
        raise FlowError('CATALOG_VERIFICATION_FAILED','发行目录未通过Windows签名校验。',422)
    return {**result,'feed':str(path),'trust':'WINDOWS_SIGNED_FILE_CATALOG','customer_deliverable':True}


def sign_feed(feed,thumbprint):
    path,catalog=_paths(feed);pin=_pin(thumbprint)
    _powershell(SIGN,path,catalog,pin)
    return verify_feed(path,pin)
