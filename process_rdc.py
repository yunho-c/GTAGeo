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

import json
import numpy as np
import logging
import sys

from pathlib import Path

from utils import check_path_exists, load_config


# Load the config file
CONFIG = load_config(Path('config.toml'))

# Get the logger
LOGGER = logging.getLogger('process_rdc')

# Import RenderDoc
check_path_exists(Path(CONFIG['Paths']['RenderDoc']), 'Check the RenderDoc installation.')
sys.path.append(str(Path(CONFIG['Paths']['RenderDoc'])))
import renderdoc


def get_drawcalls(controller: renderdoc.ReplayController) -> None:
    """
    Identifies and returns the G-buffer drawcalls and the NVIDIA TXAA drawcall.

    Args:
        controller (renderdoc.ReplayController): The replay controller of the capture file.

    Returns:
        gbuffer_drawcalls (list[renderdoc.ActionDescription]): The G-buffer drawcalls.
        rgb_drawcall (renderdoc.ActionDescription): The NVIDIA TXAA drawcall.
    """

    # List of gbuffer drawcalls that match all conditions
    gbuffer_drawcalls = []
    rgb_drawcall = None

    # Iterate over all root actions
    for action in controller.GetRootActions():

        # Criteria for G-buffer drawcalls in GTA V:
        # - The action must be a drawcall.
        # - The action must have a depth output.
        # - The action must have exactly four color outputs.
        is_drawcall = 'Draw' in action.GetName(controller.GetStructuredFile())
        has_depth = action.depthOut != renderdoc.ResourceId.Null()
        has_four_outputs = len([resource for resource in action.outputs if resource != renderdoc.ResourceId.Null()]) == 4

        # If an action fulfils all the criteria for G-buffer drawcalls, add it to the list
        if (is_drawcall and has_depth and has_four_outputs):
            gbuffer_drawcalls.append(action)

        # If an action is the 'NV TXAA resolve' drawcall, save it as RGB drawcall
        if action.children and 'NV TXAA resolve' in action.GetName(controller.GetStructuredFile()):
            rgb_drawcall = action.children[-1]

    if rgb_drawcall is None:
        # On Adreno GTA presents the resolved scene without an NVIDIA TXAA marker.
        # Story Mode capture disables the HUD and the RenderDoc overlay.
        rgb_drawcall = next((action for action in reversed(controller.GetRootActions())
                             if action.flags & renderdoc.ActionFlags.Present
                             and action.copyDestination != renderdoc.ResourceId.Null()), None)
    return gbuffer_drawcalls, rgb_drawcall


def depth_projection(matrix, min_depth, max_depth):
    """Recover device_depth = offset + scale / camera_z from the row-vector D3D transform."""
    m = np.asarray(matrix, dtype=float).reshape(4, 4)
    z, w = m[:3, 2], m[:3, 3]
    if not np.isfinite(m).all() or np.dot(w, w) < 1e-10 or not 0 <= min_depth < max_depth <= 1:
        return None
    coefficient = np.dot(z, w) / np.dot(w, w)
    if not np.allclose(z, coefficient * w, rtol=1e-4, atol=1e-8):
        return None
    offset = min_depth + (max_depth - min_depth) * coefficient
    scale = (max_depth - min_depth) * (m[3, 2] - coefficient * m[3, 3])
    if scale <= 0 or offset > 1e-8:
        return None
    return {'device_depth_offset': float(offset), 'device_depth_scale': float(scale)}


def get_depth_projection(controller, draws):
    """Read GTA's actual scene projection from a draw writing the exported depth attachment."""
    stage = renderdoc.ShaderStage.Vertex
    for draw in (draws[len(draws) // 2], draws[-1], draws[0]):
        if draw.depthOut != draws[-1].depthOut:
            continue
        controller.SetFrameEvent(draw.eventId, False)
        pipe = controller.GetPipelineState()
        ref = pipe.GetShaderReflection(stage)
        if ref is None:
            continue
        for index, block in enumerate(ref.constantBlocks):
            if block.name != 'rage_matrices':
                continue
            buffer = pipe.GetConstantBlock(stage, index, 0).descriptor
            if buffer.resource == renderdoc.ResourceId.Null():
                continue
            values = controller.GetCBufferVariableContents(
                pipe.GetGraphicsPipelineObject(), pipe.GetShader(stage), stage, ref.entryPoint,
                index, buffer.resource, buffer.byteOffset, buffer.byteSize)
            for value in values:
                if value.name != 'gWorldViewProj' or (value.rows, value.columns) != (4, 4):
                    continue
                viewport = pipe.GetViewport(0)
                projection = depth_projection(value.value.f32v[:16], viewport.minDepth, viewport.maxDepth)
                if projection is not None:
                    return dict(projection, source='rage_matrices.gWorldViewProj', event_id=draw.eventId)
    raise RuntimeError('Could not read the GTA scene depth projection from the captured vertex shader.')


def save_rgb_as_image(controller: renderdoc.ReplayController, rgb_drawcall: renderdoc.ActionDescription, file_path: Path) -> None:
    """
    Saves the RGB image of the RGB drawcall as image file.

    Args:
        controller (renderdoc.ReplayController): The replay controller of the capture file.
        rgb_drawcall (renderdoc.ActionDescription): The NVIDIA TXAA drawcall.
        file_path (string): The file path to which the images should be saved.

    Returns:
        None
    """

    # Set the controller to the correct frame event
    controller.SetFrameEvent(rgb_drawcall.eventId, False)

    # Initialize the texture save
    save_data = renderdoc.TextureSave()

    # Save the RGB image
    save_data.resourceId = (rgb_drawcall.copyDestination if rgb_drawcall.flags & renderdoc.ActionFlags.Present
                            else rgb_drawcall.outputs[0])
    save_data.destType = renderdoc.FileType.JPG
    save_data.channelExtract = -1
    save_data.alpha = renderdoc.AlphaMapping.Discard
    save_data.jpegQuality = 100
    save_texture(controller, save_data, file_path)


def save_depth_as_image(controller: renderdoc.ReplayController, last_gbuffer_drawcall: renderdoc.ActionDescription, file_path: Path) -> None:
    """
    Saves the depth buffer of the last G-Buffer drawcall as image file.

    Args:
        controller (renderdoc.ReplayController): The replay controller of the capture file.
        last_gbuffer_drawcall (renderdoc.ActionDescription): The last G-buffer drawcall.
        file_path (string): The file path to which the images should be saved.

    Returns:
        None
    """

    # Set the controller to the correct frame event
    controller.SetFrameEvent(last_gbuffer_drawcall.eventId, False)

    # Initialize the texture save
    save_data = renderdoc.TextureSave()

    # Save the depth buffer
    save_data.resourceId = last_gbuffer_drawcall.depthOut
    save_data.destType = renderdoc.FileType.EXR
    save_data.channelExtract = 0
    save_texture(controller, save_data, file_path)


def save_stencil_as_image(controller: renderdoc.ReplayController, last_gbuffer_drawcall: renderdoc.ActionDescription, file_path: Path) -> None:
    """
    Saves the stencil buffer of the last G-Buffer drawcall as image file.

    Args:
        controller (renderdoc.ReplayController): The replay controller of the capture file.
        last_gbuffer_drawcall (renderdoc.ActionDescription): The last G-buffer drawcall.
        file_path (string): The file path to which the images should be saved.

    Returns:
        None
    """

    # Set the controller to the correct frame event
    controller.SetFrameEvent(last_gbuffer_drawcall.eventId, False)

    # Initialize the texture save
    save_data = renderdoc.TextureSave()

    # Save the stencil buffer
    save_data.resourceId = last_gbuffer_drawcall.depthOut
    save_data.destType = renderdoc.FileType.PNG
    save_data.channelExtract = 1
    save_texture(controller, save_data, file_path)


def save_texture(controller, texture, path: Path) -> None:
    result = controller.SaveTexture(texture, str(path))
    if not result.OK():
        raise RuntimeError(f'Failed to write {path}: {result.Message()}')


def rdc_to_data(capture_file_path: Path, save_rgb: bool, save_depth: bool, save_stencil: bool) -> None:
    """
    Opens a RenderDoc Capture file, identifies the drawcalls, and saves the RGB image, depth buffer, and stencil buffer
    as image files.

    Args:
        capture_file_path (Path): The file path of the RDC file.
        save_rgb (bool): True if the RGB image should be extracted from the RDC file.
        save_depth (bool): True if the depth buffer should be extracted from the RDC file.
        save_stencil (bool): True if the stencil buffer should be extracted from the RDC file.

    Returns:
        None
    """

    # Open the capture file
    LOGGER.debug(f'Opening the RDC file {capture_file_path}.')
    capture_file = renderdoc.OpenCaptureFile()
    result = capture_file.OpenFile(capture_file_path, '', None)
    if not result.OK():
        try:
            capture_file.Shutdown()
        finally:
            LOGGER.error(f'The RDC file "{capture_file_path}" could not be opened.')
            raise RuntimeError(f'The RDC file "{capture_file_path}" could not be opened.')
    result, controller = capture_file.OpenCapture(renderdoc.ReplayOptions(), None)
    if not result.OK():
        try:
            controller.Shutdown()
            capture_file.Shutdown()
        finally:
            LOGGER.error(f'The RDC file "{capture_file_path}" could not be opened.')
            raise RuntimeError(f'The RDC file "{capture_file_path}" could not be opened.')

    # Get the file path and file name
    file_path = Path(capture_file_path).parent
    file_name = Path(capture_file_path).stem

    # Get the G-buffer drawcalls
    gbuffer_drawcalls, rgb_drawcall = get_drawcalls(controller)

    try:

        if save_depth and CONFIG['Generation'].get('ExportOpenCVCameras', False):
            projection = get_depth_projection(controller, gbuffer_drawcalls)
            (file_path / f'{file_name}_projection.json').write_text(json.dumps(projection), encoding='utf-8')

        # Save the depth buffer, stencil buffer, and RGB image
        if save_rgb:
            LOGGER.debug('Extracting the RGB image from the RDC file.')
            save_rgb_as_image(controller, rgb_drawcall, file_path / f'{file_name}{CONFIG['Generation']['WaitForFileRGB']}')
        if save_depth:
            LOGGER.debug('Extracting the depth buffer from the RDC file.')
            save_depth_as_image(controller, gbuffer_drawcalls[-1], file_path / f'{file_name}{CONFIG['Generation']['WaitForFileDepth']}')
        if save_stencil:
            LOGGER.debug('Extracting the stencil buffer from the RDC file.')
            save_stencil_as_image(controller, gbuffer_drawcalls[-1], file_path / f'{file_name}{CONFIG['Generation']['WaitForFileStencil']}')

    finally:

        # Close the controller and capture file
        controller.Shutdown()
        capture_file.Shutdown()