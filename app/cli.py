"""
Import the files from the import directory
"""

import sys

from . import db, importer, prices


def main():
    """
    Main function
    """
    db.init()
    try:
        result = importer.import_directory()
    except importer.ImportFileError as error:
        sys.exit(f'Error: {error}')

    print(f"Imported {result['files']} files with {result['readings']} readings "
          f"of {len(result['meters'])} meters")
    try:
        print(f'Retrieved {prices.update_prices()} new prices')
    except prices.PriceError as error:
        result['errors'].append(str(error))

    for error in result['errors']:
        print(f'Warning: {error}', file=sys.stderr)
    if result['errors']:
        sys.exit(1)


if __name__ == '__main__':
    main()
