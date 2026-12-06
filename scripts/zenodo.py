#!/usr/bin/env python3

"""Prepare CF release metadata for Zenodo/InvenioRDM."""

import argparse
import json
import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from difflib import unified_diff
import hashlib
import os
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
from urllib.parse import quote

FILES_LOCAL = Path('build/zenodo-files-local.json')

RELEASE_FILES = (
  'cf-conventions.pdf',
  'conformance.pdf'
)

RECORD = Path('zenodo-record.json')
VERSION = Path('version.adoc')
DEPOSIT = Path('build/zenodo-record-draft-deposit.json')


def read_json(path):
  return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, data):
  content = json.dumps(data, indent=2, ensure_ascii=False) + '\n'

  if path.exists() and path.read_text(encoding='utf-8') == content:
    print(f'{path}: unchanged.')
    return

  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(content, encoding='utf-8')
  print(f'{path}: updated.')


def read_version(path):
  attributes = {}

  for line in path.read_text(encoding='utf-8').splitlines():
    match = re.match(
      r'^:(version|release-date-iso|doi|publisher):\s*(.+)$',
      line
    )

    if match:
      key, value = match.groups()
      if key in attributes:
        raise ValueError(f'Duplicate release attribute: {key}')
      attributes[key] = value.strip()

  for key in ('version', 'release-date-iso', 'doi', 'publisher'):
    if not attributes.get(key):
      raise ValueError(f'Missing release attribute: {key}')

  release_date = attributes['release-date-iso']
  parsed_date = datetime.strptime(release_date, '%Y-%m-%d').date()
  if parsed_date.isoformat() != release_date:
    raise ValueError(f'Invalid ISO release date: {release_date}')

  return attributes


def update_related_identifiers(metadata, version):
  """Update known CF release URLs, preserving other relations."""

  patterns = [
    (
      r'(https://github\.com/cf-convention/cf-conventions/tree/v)'
      r'\d+\.\d+(?:\.\d+)?$',
      rf'\g<1>{version}.0'
    ),
    (
      r'(https://cfconventions\.org/Data/cf-conventions/'
      r'cf-conventions-)\d+\.\d+(/cf-conventions\.(?:html|pdf))$',
      rf'\g<1>{version}\g<2>'
    ),
    (
      r'(https://cfconventions\.org/Data/cf-documents/'
      r'requirements-recommendations/conformance-)'
      r'\d+\.\d+(\.(?:html|pdf))$',
      rf'\g<1>{version}\g<2>'
    )
  ]

  for relation in metadata.get('related_identifiers', []):
    original = relation['identifier']
    updated = original

    for pattern, replacement in patterns:
      updated = re.sub(pattern, replacement, updated)

    if updated != original:
      print(f'Updating related identifier: {updated}')
      relation['identifier'] = updated


def prepare_record(record, attributes):
  """Reconcile release metadata with version.adoc."""

  reserved_doi = record['pids']['doi']['identifier']

  if reserved_doi != attributes['doi']:
    raise ValueError(
      f'DOI mismatch: {reserved_doi} != {attributes["doi"]}'
    )

  metadata = record['metadata']

  metadata.update({
    'version': attributes['version'],
    'publication_date': attributes['release-date-iso'],
    'publisher': attributes['publisher']
  })

  update_related_identifiers(metadata, attributes['version'])

  return record


def vocabulary_id(value):
  """Reduce an expanded controlled vocabulary entry to its ID."""
  return {'id': value['id']}


def prepare_creator(creator):
  """Remove expanded vocabulary fields from creator metadata."""

  creator = deepcopy(creator)

  if 'role' in creator:
    creator['role'] = vocabulary_id(creator['role'])

  if 'affiliations' in creator:
    creator['affiliations'] = [
      {'id': affiliation['id']}
      if affiliation.get('id')
      else {'name': affiliation['name']}
      for affiliation in creator['affiliations']
    ]

  return creator


def prepare_deposit(record):
  """Generate the InvenioRDM draft update payload."""

  metadata = deepcopy(record['metadata'])

  metadata['resource_type'] = vocabulary_id(
    metadata['resource_type']
  )

  if 'rights' in metadata:
    metadata['rights'] = [
      vocabulary_id(right) if right.get('id') else right
      for right in metadata['rights']
    ]

  for field in ('creators', 'contributors'):
    if field in metadata:
      metadata[field] = [
        prepare_creator(creator)
        for creator in metadata[field]
      ]

  for relation in metadata.get('related_identifiers', []):
    for field in ('relation_type', 'resource_type'):
      if field in relation:
        relation[field] = vocabulary_id(relation[field])

  access = {
    'record': record['access']['record'],
    'files': record['access']['files']
  }

  embargo = record['access'].get('embargo')

  if embargo and embargo.get('active'):
    access['embargo'] = {
      key: embargo[key]
      for key in ('active', 'until', 'reason')
      if embargo.get(key) is not None
    }

  deposit = {
    'metadata': metadata,
    'access': access,
    'files': {
      'enabled': record['files']['enabled']
    }
  }

  if 'custom_fields' in record:
    deposit['custom_fields'] = deepcopy(record['custom_fields'])

  return deposit


def normalize_record(remote):
  """Extract the persistent representation of an InvenioRDM record."""

  return {
    'id': remote['id'],
    'pids': remote['pids'],
    'parent': {
      'id': remote['parent']['id'],
      'pids': remote['parent']['pids'],
      'communities': {
        'ids': remote['parent']['communities'].get('ids'),
        'default': remote['parent']['communities'].get('default')
      }
    },
    'versions': remote['versions'],
    'metadata': remote['metadata'],
    'custom_fields': remote.get('custom_fields'),
    'access': {
      'record': remote['access']['record'],
      'files': remote['access']['files'],
      'embargo': remote['access'].get('embargo')
    },
    'files': remote['files']
  }


def validate_remote_record(local, remote):
  """Ensure that both records refer to the same Zenodo draft."""

  if local['id'] != remote['id']:
    raise ValueError('Record ID mismatch.')

  if local['pids']['doi']['identifier'] != remote['pids']['doi']['identifier']:
    raise ValueError('DOI mismatch.')

  if local['parent']['id'] != remote['parent']['id']:
    raise ValueError('Parent record ID mismatch.')

  if not remote.get('is_draft') or remote.get('is_published'):
    raise ValueError('The remote record is not an unpublished draft.')

  if not remote['metadata'].get('creators'):
    raise ValueError('The remote record has no creators.')


def diff_records(local, remote):
  """Compare two persistent record representations."""

  local_lines = (
    json.dumps(local, indent=2, ensure_ascii=False, sort_keys=True) + '\n'
  ).splitlines(keepends=True)

  remote_lines = (
    json.dumps(remote, indent=2, ensure_ascii=False, sort_keys=True) + '\n'
  ).splitlines(keepends=True)

  changes = ''.join(unified_diff(
    local_lines,
    remote_lines,
    fromfile='local',
    tofile='remote'
  ))

  if changes:
    print(changes, end='')
  else:
    print('Local and remote records are identical.')


def import_record(local, remote):
  """Import a reviewed remote draft into the local record."""

  validate_remote_record(local, remote)

  if local['metadata']['version'] != remote['metadata'].get('version'):
    raise ValueError('Release version mismatch.')

  if len(local['metadata']['creators']) != len(remote['metadata']['creators']):
    raise ValueError('Creator count mismatch. Review the differences first.')

  return normalize_record(remote)


def file_checksum(path):
  """Calculate an MD5 checksum using the InvenioRDM format."""

  digest = hashlib.md5()

  with path.open('rb') as file:
    for chunk in iter(lambda: file.read(1024 * 1024), b''):
      digest.update(chunk)

  return f'md5:{digest.hexdigest()}'


def prepare_files(artifact_dir):
  """Generate the inventory of local release artifacts."""

  entries = []

  for filename in RELEASE_FILES:
    path = artifact_dir / filename

    if not path.is_file():
      raise ValueError(f'Missing release artifact: {path}')

    size = path.stat().st_size

    if size == 0:
      raise ValueError(f'Empty release artifact: {path}')

    entries.append({
      'key': filename,
      'size': size,
      'checksum': file_checksum(path)
    })

  return {
    'entries': entries
  }


def index_files(inventory):
  """Index file entries by their deposit key."""

  entries = {}

  for entry in inventory['entries']:
    key = entry['key']

    if key in entries:
      raise ValueError(f'Duplicate file key: {key}')

    entries[key] = entry

  return entries


def compare_files(local, remote):
  """Compare local artifacts with the remote file inventory."""

  local_entries = index_files(local)
  remote_entries = index_files(remote)

  results = []

  for key in sorted(local_entries.keys() | remote_entries.keys()):
    local_file = local_entries.get(key)
    remote_file = remote_entries.get(key)

    if remote_file is None:
      status = 'NEW'

    elif local_file is None:
      status = 'REMOTE_ONLY'

    elif remote_file.get('status') != 'completed':
      status = 'INCOMPLETE'

    elif (
      local_file['size'] == remote_file.get('size')
      and local_file['checksum'] == remote_file.get('checksum')
    ):
      status = 'UNCHANGED'

    else:
      status = 'MODIFIED'

    results.append({
      'key': key,
      'status': status,
      'local': local_file,
      'remote': remote_file
    })

  return results


class NoRedirect(HTTPRedirectHandler):
  """Prevent unexpected redirects of authenticated requests."""

  def redirect_request(self, req, fp, code, msg, headers, newurl):
    return None


class ZenodoClient:
  """Minimal REST client for Zenodo draft file operations."""

  def __init__(self):
    self.url = os.environ.get(
      'ZENODO_URL', 'https://zenodo.org'
    ).rstrip('/')

    if self.url not in (
      'https://zenodo.org',
      'https://sandbox.zenodo.org'
    ):
      raise ValueError(f'Unsupported Zenodo URL: {self.url}')

    self.token = os.environ.get('ZENODO_ACCESS_TOKEN')
    self.record_id = os.environ.get('ZENODO_DEPOSIT_ID')

    if not self.token:
      raise ValueError('ZENODO_ACCESS_TOKEN is not defined.')

    if not self.record_id or not self.record_id.isdigit():
      raise ValueError('Invalid ZENODO_DEPOSIT_ID.')

    self.draft_url = (
      f'{self.url}/api/records/{self.record_id}/draft'
    )

    self.opener = build_opener(NoRedirect())

  def request(self, method, url, data=None, content_type=None,
              accept='application/json'):

    headers = {
      'Authorization': f'Bearer {self.token}',
      'Accept': accept
    }

    if content_type:
      headers['Content-Type'] = content_type

    request = Request(
      url,
      data=data,
      headers=headers,
      method=method
    )

    try:
      with self.opener.open(request, timeout=300) as response:
        body = response.read()
        print(f'{method} {url}: HTTP {response.status}')
        return json.loads(body) if body else None

    except HTTPError as error:
      body = error.read().decode('utf-8', errors='replace')
      raise ValueError(
        f'{method} {url}: HTTP {error.code}\n{body}'
      ) from error

    except URLError as error:
      raise ValueError(
        f'{method} {url}: {error.reason}'
      ) from error

  def get_draft(self):
    return self.request(
      'GET',
      self.draft_url,
      accept='application/vnd.inveniordm.v1+json'
    )

  def get_files(self):
    return self.request(
      'GET',
      f'{self.draft_url}/files'
    )

  def delete_file(self, key):
    return self.request(
      'DELETE',
      f'{self.draft_url}/files/{quote(key, safe="")}'
    )

  def initialize_file(self, key):
    return self.request(
      'POST',
      f'{self.draft_url}/files',
      data=json.dumps([{'key': key}]).encode('utf-8'),
      content_type='application/json'
    )

  def upload_content(self, key, content):
    return self.request(
      'PUT',
      f'{self.draft_url}/files/{quote(key, safe="")}/content',
      data=content,
      content_type='application/octet-stream'
    )

  def commit_file(self, key):
    return self.request(
      'POST',
      f'{self.draft_url}/files/{quote(key, safe="")}/commit'
    )


def upload_files(record, artifact_dir, inventory, execute=False, replace=False):
  """Upload new artifacts and explicitly authorized replacements."""

  current = prepare_files(artifact_dir)

  if current != inventory:
    raise ValueError(
      'Local artifacts differ from the inventory. '
      'Regenerate the inventory first.'
    )

  client = ZenodoClient()

  if str(record['id']) != client.record_id:
    raise ValueError('ZENODO_DEPOSIT_ID does not match the local record.')

  remote_record = client.get_draft()
  validate_remote_record(record, remote_record)

  if (
    record['metadata']['version']
    != remote_record['metadata'].get('version')
  ):
    raise ValueError('Release version mismatch.')

  remote = client.get_files()
  results = compare_files(inventory, remote)

  print('\nUpload plan:')

  for result in results:
    print(f'{result["status"]:12} {result["key"]}')

  blocked = [
    result for result in results
    if result['status'] == 'INCOMPLETE'
    or (result['status'] == 'MODIFIED' and not replace)
  ]

  if blocked:
    raise ValueError(
      'Incomplete files require manual resolution; modified files '
      'require --replace.'
    )

  if not execute:
    print('\nDry run: no remote changes made.')
    return

  for result in results:
    if result['status'] not in ('NEW', 'MODIFIED'):
      continue

    key = result['key']
    path = artifact_dir / key
    expected = result['local']
    content = path.read_bytes()

    checksum = f'md5:{hashlib.md5(content).hexdigest()}'

    if (
      len(content) != expected['size']
      or checksum != expected['checksum']
    ):
      raise ValueError(f'Artifact changed after inventory: {key}')

    if result['status'] == 'MODIFIED':
      # Recheck the target immediately before deleting it.
      current_remote = index_files(client.get_files()).get(key)
      previous = result['remote']
      fields = ('key', 'id', 'status', 'size', 'checksum')
      if current_remote is None or any(
        current_remote.get(field) != previous.get(field)
        for field in fields
      ):
        raise ValueError(f'Remote file changed after planning: {key}')

      print(f'\nReplacing {key}')
      client.delete_file(key)
    else:
      print(f'\nUploading {key}')

    try:
      client.initialize_file(key)
      client.upload_content(key, content)
      client.commit_file(key)
    except (OSError, ValueError, KeyError, TypeError) as error:
      raise ValueError(
        f'Upload failed for {key}; inspect remote inventory before retrying. '
        f'{error}'
      ) from error

  print('\nVerifying remote inventory:')

  remote = client.get_files()
  results = compare_files(inventory, remote)

  for result in results:
    print(f'{result["status"]:12} {result["key"]}')

  if any(
    result['status'] not in ('UNCHANGED', 'REMOTE_ONLY')
    for result in results
  ):
    raise ValueError('Remote file verification failed.')

  print('\nAll expected artifacts verified successfully.')


def main():
  parser = argparse.ArgumentParser(description=__doc__)

  parser.add_argument(
    'command',
    choices=(
      'prepare',
      'deposit',
      'diff',
      'import',
      'files',
      'files-diff',
      'files-upload'
    )
  )

  parser.add_argument('--remote', type=Path)
  parser.add_argument('--record', type=Path, default=RECORD)
  parser.add_argument('--version-adoc', type=Path, default=VERSION)
  parser.add_argument('--output', type=Path, default=DEPOSIT)
  parser.add_argument('--artifact-dir', type=Path)
  parser.add_argument('--inventory', type=Path, default=FILES_LOCAL)

  mode = parser.add_mutually_exclusive_group()
  mode.add_argument('--dry-run', action='store_true')
  mode.add_argument('--execute', action='store_true')
  parser.add_argument('--replace', action='store_true',
                      help='Allow replacement of modified draft files.')

  args = parser.parse_args()

  if (args.dry_run or args.execute or args.replace) and args.command != 'files-upload':
    parser.error('--dry-run, --execute and --replace are only valid for files-upload.')

  try:
    record = read_json(args.record)

    if args.command == 'prepare':
      attributes = read_version(args.version_adoc)
      record = prepare_record(record, attributes)
      write_json(args.record, record)

    elif args.command == 'deposit':
      deposit = prepare_deposit(record)
      write_json(args.output, deposit)
    elif args.command in ('diff', 'import'):
      if args.remote is None:
        raise ValueError('--remote is required.')

      remote = read_json(args.remote)

      validate_remote_record(record, remote)

      if args.command == 'diff':
        diff_records(record, normalize_record(remote))

      elif args.command == 'import':
        record = import_record(record, remote)
        write_json(args.record, record)
    elif args.command == 'files':
      if args.artifact_dir is None:
        raise ValueError('--artifact-dir is required.')

      inventory = prepare_files(args.artifact_dir)
      write_json(args.inventory, inventory)

    elif args.command == 'files-diff':
      if args.remote is None:
        raise ValueError('--remote is required.')

      local = read_json(args.inventory)
      remote = read_json(args.remote)

      for result in compare_files(local, remote):
        print(f'{result["status"]:12} {result["key"]}')

    elif args.command == 'files-upload':
      if args.artifact_dir is None:
        raise ValueError('--artifact-dir is required.')

      inventory = read_json(args.inventory)

      upload_files(
        record,
        args.artifact_dir,
        inventory,
        execute=args.execute,
        replace=args.replace
      )

    else:
      raise ValueError(f'Unhandled command: {args.command}')

  except (OSError, ValueError, KeyError, TypeError) as error:
    parser.exit(1, f'ERROR: {error}\n')


if __name__ == '__main__':
  main()
