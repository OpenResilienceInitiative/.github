"""Reconcile recent issue authors. Never infer implementation from a mention."""
import os
from datetime import datetime, timedelta, timezone
from qa_internal_mover import ORG, gql, rest

TEAM = {name.lower(): name for name in (
    'Storypapst', 'shazia-k', 'Shirloin', 'dave-andrew', 'Hassan9215', 'nikunjdecyb')}
TEAM['kiodreambau'] = 'Storypapst'
QUERY = """
query($filter:String!, $cursor:String) {
  search(query:$filter, type:ISSUE, first:50, after:$cursor) {
    issueCount pageInfo { endCursor hasNextPage }
    nodes { ... on Issue {
      repository { name } number author { login }
      assignees(first:10) { nodes { login } }
    }}
  }
}
"""


def route(item, dry_run):
    repo = item['repository']['name']
    if repo != '.github' and not repo.startswith('ORISO-'):
        return
    owner = TEAM.get((item.get('author') or {}).get('login', '').lower())
    current = {a['login'].lower() for a in item['assignees']['nodes']}
    if not owner or owner.lower() in current:
        return
    number = item['number']
    print('Preview' if dry_run else 'Assign', repo, number, owner)
    if dry_run:
        return
    result = rest('POST', f'/repos/{ORG}/{repo}/issues/{number}/assignees',
                  {'assignees': [owner]})
    if not current | {owner.lower()} <= {a['login'].lower() for a in result['assignees']}:
        raise RuntimeError(f'Check assignment on {repo}#{number}')


def main():
    if not os.environ.get('GH_TOKEN'):
        raise SystemExit('Missing ORISO_PROJECT_AUTOMATION_TOKEN')
    since = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M:%SZ')
    cursor = None
    while True:
        page = gql(QUERY, filter=f'org:{ORG} is:issue is:open created:>={since}', cursor=cursor)['search']
        if page['issueCount'] > 1000:
            raise RuntimeError('Issue search truncated')
        for issue in page['nodes']:
            if issue:
                route(issue, os.environ.get('DRY_RUN', 'true') != 'false')
        if not page['pageInfo']['hasNextPage']:
            return
        cursor = page['pageInfo']['endCursor']


if __name__ == '__main__':
    main()
