"""Import one method in an isolated interpreter, without models or containers."""
import argparse


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('method',choices=('skillpatch','skillopt','trace2skill','evoskill','skillaligner'))
    args=parser.parse_args(argv)
    from .handlers import _check_dependencies
    _check_dependencies((args.method,))
    print(args.method+': imports ready; no live model or container call')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
