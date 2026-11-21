import argparse
import logging
from pipeline.run import execute

def main():
    parser = argparse.ArgumentParser(description='Public-source internship tracker')
    parser.add_argument('command', choices=['run', 'digest', 'discover-preview'])
    parser.add_argument('--dry-run', action='store_true', help='No Notion writes or email sends')
    parser.add_argument('--digest-preview', metavar='OUT.html', help='Render HTML without sending (also prevents Notion writes)')
    parser.add_argument('--config', default=None)
    parser.add_argument('--report', default='artifacts/run-report.json')
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format='%(levelname)s: %(message)s')
    execute(args.command, args.dry_run, args.digest_preview, args.report, args.config)

if __name__ == '__main__':
    main()
