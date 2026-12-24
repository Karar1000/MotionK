"""python -m motiontrack.studio clip.mp4        open the page on a clip and track its camera
python -m motiontrack.studio https://site.com  the same for a website: record it and recreate its motion
python -m motiontrack.studio serve             only the page
python -m motiontrack.studio track|recreate SESSION   only the job (what the agent's tools start)"""
import argparse
import sys
import traceback
import webbrowser


def main():
    argv = sys.argv[1:]
    if argv and argv[0] not in ('serve', 'track', 'recreate', 'open', '-h', '--help'):
        argv.insert(0, 'open')
    ap = argparse.ArgumentParser(prog='python -m motiontrack.studio', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('open')
    p.add_argument('footage')
    p.add_argument('--title')
    p.add_argument('--first', type=int)
    p.add_argument('--last', type=int)
    p.add_argument('--fps', type=float)
    p.add_argument('--lens-mm', type=float)
    p.add_argument('--no-browser', action='store_true')
    p = sub.add_parser('serve')
    p.add_argument('--port', type=int)
    p = sub.add_parser('track')
    p.add_argument('session')
    p.add_argument('--lens-mm', type=float)
    p = sub.add_parser('recreate')
    p.add_argument('session')
    p.add_argument('--seconds', type=float)
    p.add_argument('--scroll', type=int)
    p.add_argument('--start', type=float)
    p.add_argument('--enter')
    o = ap.parse_args(argv)
    from . import server
    from .store import Session
    if o.cmd == 'serve':
        srv = server.make_server(o.port or server.PORT)
        print(f'MotionK Studio on http://127.0.0.1:{srv.server_address[1]}', flush=True)
        return srv.serve_forever()
    if o.cmd == 'open':
        s = Session.create(o.footage, o.title, o.first, o.last, o.fps)
        url = f'{server.ensure()}/#{s.id}'
        print(url, flush=True)
        if not o.no_browser:
            webbrowser.open(url)
    else:
        s = Session(o.session)
    from . import camera, site
    try:
        if s.web:
            print(site.verdict(site.run(s, *(getattr(o, k, None) for k in ('seconds', 'scroll', 'start', 'enter')))), flush=True)
        else:
            print(camera.verdict(camera.run(s, o.lens_mm)), flush=True)
    except Exception as e:
        traceback.print_exc()
        s.add('motionk', 'failed', text=f'{type(e).__name__}: {e}')
        sys.exit(1)


if __name__ == '__main__':
    main()
