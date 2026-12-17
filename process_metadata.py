# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nicolai Skutsch
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import argparse
import csv
import logging
import sys

from pathlib import Path

from utils import check_path_exists, configure_logging, load_config


# Get the logger
LOGGER = logging.getLogger('process_metadata')


def create_trajectory_from_metadata(file_path_metadata: Path, file_path_trajectory: Path, *, config=None) -> None:
    """
    Creates a Reality Scan trajectory file for all overlapping aerial-view images from the metadata file.

    Args:
        file_path_metadata (Path): The file path to the metadata file.
        file_path_trajectory (Path): The file path to the trajectory file.
        config (dict): Loaded GTAGeo settings, defaulting to config.toml.

    Returns:
        None
    """

    # Name of the folder that contains the overlapping aerial-view images
    if config is None:
        config = load_config(Path('config.toml'))
    aerial_view_area_folder = Path(config['Paths']['DataAerialViewArea']).name

    # Read the metadata from the metadata file, keeping only the latest entry for each file
    LOGGER.info(f'Reading the metadata from "{file_path_metadata}".')
    metadata = {}
    with file_path_metadata.open('r', encoding='utf-8-sig', newline='') as f:
        csv_reader = csv.DictReader(f, delimiter=';')
        for line in csv_reader:
            metadata[line['file']] = line

    # Filter out the metadata that belongs to the overlapping aerial-view images
    LOGGER.info('Filtering the metadata for the overlapping aerial-view images.')
    trajectory = []
    for file, line in metadata.items():
        folder, file_name = file.replace('\\', '/').split('/', 1)
        if folder != aerial_view_area_folder:
            continue

        position = [float(value) for value in line['position'].strip('[]').split(',')]
        rotation = [float(value) for value in line['rotation'].strip('[]').split(',')]

        trajectory.append({'file_name': f'{file_name}_rgb.jpg',
                            'x': position[0],
                            'y': position[1],
                            'z': position[2],
                            'yaw': rotation[2],
                            'pitch': rotation[0],
                            'roll': rotation[1]})

    # Sort the trajectory by file name for a deterministic output
    trajectory.sort(key=lambda row: row['file_name'])

    # Write the trajectory file
    LOGGER.info(f'Writing {len(trajectory)} images to the trajectory file "{file_path_trajectory}".')
    with file_path_trajectory.open('w', newline='') as f:
        csv_writer = csv.DictWriter(f, delimiter=';', fieldnames=['file_name', 'x', 'y', 'z', 'yaw', 'pitch', 'roll'])
        csv_writer.writeheader()
        for row in trajectory:
            csv_writer.writerow(row)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if '--static-geometry' in args:
        # This offline path needs neither the live capture backend nor an aerial trajectory.
        from static_geometry.__main__ import main as geometry_main
        args.remove('--static-geometry')
        return geometry_main(['build', *args], build_prog='process_metadata.py --static-geometry')
    parser = argparse.ArgumentParser(description='Create a RealityScan trajectory from GTAGeo metadata.')
    parser.add_argument('--static-geometry', action='store_true',
                        help='Build a static mesh reference instead. Use --static-geometry --help for options.')
    parser.add_argument('--config', type=Path, default=Path('config.toml'))
    options = parser.parse_args(args)
    config = load_config(options.config)

    # Configure the logging
    configure_logging(Path(config['Paths']['Logs']), config['Logging']['Level'])

    # Check if the metadata file exists
    check_path_exists(Path(config['Paths']['Data']) / 'metadata.csv', 'Check the data generation results.')

    # Create the trajectory file
    data = Path(config['Paths']['Data'])
    create_trajectory_from_metadata(data / 'metadata.csv', data / 'trajectory.csv', config=config)


if __name__ == '__main__':
    main()
