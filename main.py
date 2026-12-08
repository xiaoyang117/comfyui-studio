"""Local web entry point with optional read-only setup checks."""
import argparse
import importlib.util
from pathlib import Path
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(description='ComfyUI Studio · 个人网页工作台')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--offline', action='store_true', help='兼容旧桌面启动参数；网页工作台始终不连接 Bot')
    mode.add_argument('--check', action='store_true', help='检查环境和配置，不访问网络')
    mode.add_argument('--check-comfy', action='store_true', help='检查环境、配置和 ComfyUI 节点，不提交绘图任务')
    parser.add_argument('--port', type=int, default=8189, help='Web 工作台端口，默认 8189')
    parser.add_argument('--host', default='127.0.0.1', help='监听地址，默认仅本机可访问；需要局域网访问时可显式设置')
    parser.add_argument('--public-url', default='', help='公开访问地址，例如 https://studio.example.com')
    parser.add_argument('--no-browser', action='store_true', help='启动 Web 后不自动打开浏览器')
    parser.add_argument('--json', action='store_true', help='以 JSON 输出检查结果')
    parser.add_argument('--report', type=Path, help='将检查结果写入指定文件')
    args = parser.parse_args(argv)
    checking = args.check or args.check_comfy
    if (args.json or args.report) and not checking:
        parser.error('--json 和 --report 需与 --check 或 --check-comfy 一起使用')
    if not 1 <= args.port <= 65535:
        parser.error('端口须在 1～65535 之间')
    from studio.web_access import bind_host, public_origin
    try:
        bind_host(args.host)
        public_origin(args.public_url)
    except ValueError as exc:
        parser.error(str(exc))
    required = ('httpx', 'aiohttp', 'PIL', 'win32crypt', 'cryptography')
    missing = [name for name in required if importlib.util.find_spec(name) is None]
    if missing:
        message = '缺少运行依赖：' + '、'.join(missing) + '\n请先运行：powershell -File scripts/start.ps1 -Setup'
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(message, encoding='utf-8')
        if sys.stderr:
            print(message, file=sys.stderr)
        return 1
    if checking:
        from studio.diagnostics import run_checks
        return run_checks(connect=args.check_comfy, as_json=args.json, report=args.report)
    from studio.web_app import main as web_main
    return web_main(port=args.port, offline=args.offline, open_browser=not args.no_browser,
                    host=args.host, public_url=args.public_url)


if __name__ == '__main__':
    raise SystemExit(main())
