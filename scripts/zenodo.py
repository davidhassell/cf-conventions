#!/usr/bin/env python3

"""Prepare CF release metadata for Zenodo/InvenioRDM."""

import argparse
import json
import re
from copy import deepcopy
from datetime import date
from pathlib import Path
from difflib import unified_diff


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

  date.fromisoformat(attributes['release-date-iso'])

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

def main():
  parser = argparse.ArgumentParser(description=__doc__)

  parser.add_argument(
    'command',
    choices=('prepare', 'deposit', 'diff', 'import')
  )
  parser.add_argument('--remote', type=Path)
  parser.add_argument('--record', type=Path, default=RECORD)
  parser.add_argument('--version-adoc', type=Path, default=VERSION)
  parser.add_argument('--output', type=Path, default=DEPOSIT)

  args = parser.parse_args()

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

  except (OSError, ValueError, KeyError, TypeError) as error:
    parser.exit(1, f'ERROR: {error}\n')


if __name__ == '__main__':
  main()
