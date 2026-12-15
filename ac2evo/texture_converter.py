"""AC1 texture (DDS / PNG / JPG) -> AC EVO official .texture (TextureMetadata) + 64KB linear-tiled .texturemips converter."""
from __future__ import annotations

import io
import math
import struct
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageFilter

from .proto_loader import get_message_class

# AC EVO PixelFormat enum values (verified from Renderer.proto)
PIXEL_FORMAT_R8G8B8A8_UNORM = 2
PIXEL_FORMAT_R8G8B8A8_UNORM_SRGB = 3
PIXEL_FORMAT_B8G8R8A8_UNORM = 5
PIXEL_FORMAT_B8G8R8A8_UNORM_SRGB = 6
PIXEL_FORMAT_BC1_UNORM = 12
PIXEL_FORMAT_BC1_UNORM_SRGB = 13
PIXEL_FORMAT_BC3_UNORM = 16
PIXEL_FORMAT_BC3_UNORM_SRGB = 17
PIXEL_FORMAT_BC4_UNORM = 27
PIXEL_FORMAT_BC5_UNORM = 35

TILE_BYTES = 65536  # 64 KiB DX12 tile


@dataclass
class ConvertedTexture:
    texture_meta_bytes: bytes
    texture_mips_bytes: bytes
    width: int
    height: int
    mip_levels: int
    pixel_format: int


def _next_pow2_clamped(v: int, max_dim: int = 2048) -> int:
    v = max(4, min(max_dim, v))
    p = 1
    while p < v:
        p <<= 1
    # Prefer nearest power of two without upscaling wildly
    if p > max_dim:
        p = max_dim
    elif p > v and (p // 2) >= max(4, int(v * 0.75)):
        p //= 2
    return p


def _tile_rgba_or_bgra_mips(mip_arrays: List[np.ndarray], pixel_format: int) -> Tuple[bytes, dict]:
    """Tile a mip pyramid of (H, W, 4) uint8 arrays into 64 KiB 128x128 linear-scanline tiles."""
    tile_w, tile_h = 128, 128
    row_pitch = tile_w * 4  # 512 bytes
    tile_offsets: List[int] = []
    tile_counts: List[int] = []
    row_pitches: List[int] = []
    chunks: List[bytes] = []
    cur_tile = 0

    for arr in mip_arrays:
        h, w, _ = arr.shape
        tx_count = max(1, math.ceil(w / tile_w))
        ty_count = max(1, math.ceil(h / tile_h))
        tile_offsets.append(cur_tile)
        ntiles = tx_count * ty_count
        tile_counts.append(ntiles)
        cur_tile += ntiles

        for ty in range(ty_count):
            y0 = ty * tile_h
            y1 = min(h, y0 + tile_h)
            rh = y1 - y0
            for tx in range(tx_count):
                x0 = tx * tile_w
                x1 = min(w, x0 + tile_w)
                rw = x1 - x0
                tile = np.zeros((tile_h, tile_w, 4), dtype=np.uint8)
                tile[:rh, :rw, :] = arr[y0:y1, x0:x1, :]
                chunks.append(tile.tobytes())
                row_pitches.append(row_pitch)

    info = {
        "tile_w": tile_w,
        "tile_h": tile_h,
        "offsets": tile_offsets,
        "counts": tile_counts,
        "row_pitches": row_pitches,
    }
    return b"".join(chunks), info


def _tile_bc_mips(
    mip_blocks: List[Tuple[int, int, bytes]],
    block_bytes: int,
    tile_w: int,
    tile_h: int,
) -> Tuple[bytes, dict]:
    """Tile a mip pyramid of raw BCn block buffers into 64 KiB linear-block-row tiles."""
    tbw = tile_w // 4  # blocks per tile row (128 for BC1/BC4, 64 for BC3/BC5)
    tbh = tile_h // 4  # block-rows per tile (64)
    row_pitch = tbw * block_bytes  # 1024 bytes
    assert row_pitch * tbh == TILE_BYTES

    tile_offsets: List[int] = []
    tile_counts: List[int] = []
    row_pitches: List[int] = []
    chunks: List[bytes] = []
    cur_tile = 0

    for w, h, raw_mip in mip_blocks:
        bw = max(1, (w + 3) // 4)
        bh = max(1, (h + 3) // 4)
        expected = bw * bh * block_bytes
        if len(raw_mip) < expected:
            raw_mip = raw_mip + b"\x00" * (expected - len(raw_mip))
        src = np.frombuffer(raw_mip[:expected], dtype=np.uint8).reshape(bh, bw, block_bytes)

        tx_count = max(1, math.ceil(bw / tbw))
        ty_count = max(1, math.ceil(bh / tbh))
        tile_offsets.append(cur_tile)
        ntiles = tx_count * ty_count
        tile_counts.append(ntiles)
        cur_tile += ntiles

        for ty in range(ty_count):
            by0 = ty * tbh
            by1 = min(bh, by0 + tbh)
            rbh = by1 - by0
            for tx in range(tx_count):
                bx0 = tx * tbw
                bx1 = min(bw, bx0 + tbw)
                rbw = bx1 - bx0
                tile = np.zeros((tbh, tbw, block_bytes), dtype=np.uint8)
                tile[:rbh, :rbw, :] = src[by0:by1, bx0:bx1, :]
                chunks.append(tile.tobytes())
                row_pitches.append(row_pitch)

    info = {
        "tile_w": tile_w,
        "tile_h": tile_h,
        "offsets": tile_offsets,
        "counts": tile_counts,
        "row_pitches": row_pitches,
    }
    return b"".join(chunks), info


def _build_texture_metadata(
    width: int,
    height: int,
    mip_levels: int,
    pixel_format: int,
    tiling_dict: dict,
    source_name: str = "",
) -> bytes:
    TM = get_message_class("TextureMetadata")
    tm = TM()
    tm.width = width
    tm.height = height
    tm.mipLevels = mip_levels
    tm.depthOrArraySize = 1
    tm.format = pixel_format
    tm.isCubemap = False
    tm.isVolume = False
    tm.isTiled = True
    if source_name:
        tm.sourceImages.importPaths.append(source_name)
    tm.sourceImages.width = width
    tm.sourceImages.height = height
    tm.sourceImages.mipLevels = mip_levels
    tm.sourceImages.arraySize = 1
    tm.sourceImages.format = pixel_format
    tm.tilingInfo.tileWidthInTexels = tiling_dict["tile_w"]
    tm.tilingInfo.tileHeightInTexels = tiling_dict["tile_h"]
    tm.tilingInfo.tileDepthInTexels = 1
    tm.tilingInfo.tileOffsetForSubresource.extend(tiling_dict["offsets"])
    tm.tilingInfo.tileCountForSubresource.extend(tiling_dict["counts"])
    tm.tilingInfo.rowPitchForTile.extend(tiling_dict["row_pitches"])
    return tm.SerializeToString()


def _try_parse_direct_bc_dds(raw: bytes, is_srgb: bool) -> Optional[ConvertedTexture]:
    """Fast lossless direct-tiling path for DDS BC1 (DXT1), BC3 (DXT5), BC4 (ATI1), BC5 (ATI2)."""
    if len(raw) < 128 or raw[:4] != b"DDS ":
        return None
    hdr_size, flags, height, width, _pitch, _depth, mip_count = struct.unpack_from("<7I", raw, 4)
    if hdr_size != 124 or width < 4 or height < 4 or width > 8192 or height > 8192:
        return None
    pf_flags = struct.unpack_from("<I", raw, 80)[0]
    fourcc = raw[84:88]
    data_off = 128

    dxgi_fmt = 0
    if fourcc == b"DX10":
        if len(raw) < 148:
            return None
        dxgi_fmt = struct.unpack_from("<I", raw, 128)[0]
        data_off = 148

    # Map DDS format -> (AC EVO PixelFormat, block_bytes, tile_w, tile_h)
    spec = None
    if fourcc == b"DXT1" or dxgi_fmt in (71, 72):
        spec = (PIXEL_FORMAT_BC1_UNORM_SRGB if is_srgb else PIXEL_FORMAT_BC1_UNORM, 8, 512, 256)
    elif fourcc == b"DXT5" or dxgi_fmt in (77, 78):
        spec = (PIXEL_FORMAT_BC3_UNORM_SRGB if is_srgb else PIXEL_FORMAT_BC3_UNORM, 16, 256, 256)
    elif fourcc == b"ATI1" or dxgi_fmt in (80,):
        spec = (PIXEL_FORMAT_BC4_UNORM, 8, 512, 256)
    elif fourcc in (b"ATI2", b"BC5 ", b"BC5U") or dxgi_fmt in (83,):
        spec = (PIXEL_FORMAT_BC5_UNORM, 16, 256, 256)
    else:
        return None

    evo_fmt, blk_bytes, tile_w, tile_h = spec
    # Only direct-copy if dimensions are multiples of 4 (required for DX12 BC textures)
    if (width % 4) != 0 or (height % 4) != 0:
        return None

    n_mips = max(1, mip_count)
    mip_blocks: List[Tuple[int, int, bytes]] = []
    pos = data_off
    mw, mh = width, height
    for _ in range(n_mips):
        bw = max(1, (mw + 3) // 4)
        bh = max(1, (mh + 3) // 4)
        sz = bw * bh * blk_bytes
        if pos + sz > len(raw):
            break
        mip_blocks.append((mw, mh, raw[pos : pos + sz]))
        pos += sz
        if mw == 1 and mh == 1:
            break
        mw = max(1, mw // 2)
        mh = max(1, mh // 2)

    if not mip_blocks:
        return None

    # Cap huge 4K/8K textures to 2048 by dropping top mips if mips are available!
    while len(mip_blocks) > 1 and (mip_blocks[0][0] > 2048 or mip_blocks[0][1] > 2048):
        mip_blocks.pop(0)

    final_w, final_h = mip_blocks[0][0], mip_blocks[0][1]
    mips_bytes, tiling = _tile_bc_mips(mip_blocks, blk_bytes, tile_w, tile_h)
    meta_bytes = _build_texture_metadata(final_w, final_h, len(mip_blocks), evo_fmt, tiling)
    return ConvertedTexture(
        texture_meta_bytes=meta_bytes,
        texture_mips_bytes=mips_bytes,
        width=final_w,
        height=final_h,
        mip_levels=len(mip_blocks),
        pixel_format=evo_fmt,
    )


def _resize_rgba_straight(
    img: Image.Image,
    size: Tuple[int, int],
    resample: Image.Resampling = Image.Resampling.LANCZOS,
) -> Image.Image:
    """Resize an RGBA image WITHOUT Pillow's premultiplied-alpha RGB destruction.

    Pillow's RGBA `.resize()`/`.thumbnail()` premultiplies RGB by A before filtering,
    permanently wiping RGB to (0,0,0) wherever A == 0 (catastrophic for AC1
    `ksPerPixelMultiMap` textures like Audi R8 `2022_Chassis_P.dds` & `LIGHTS.dds`
    where A == 0 is the paint detail blend mask, NOT transparency!).
    """
    rgba = img.convert("RGBA")
    if rgba.size == size:
        return rgba
    rgb = rgba.convert("RGB").resize(size, resample)
    a = rgba.getchannel("A").resize(size, resample)
    out = rgb.convert("RGBA")
    out.putalpha(a)
    return out


def _thumbnail_rgba_straight(
    img: Image.Image,
    max_dim: int,
    resample: Image.Resampling = Image.Resampling.BILINEAR,
) -> Image.Image:
    """Aspect-preserving straight-alpha downscale to fit within (max_dim, max_dim)."""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    if max(w, h) <= max_dim:
        return rgba
    scale = max_dim / float(max(w, h))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    return _resize_rgba_straight(rgba, (nw, nh), resample=resample)


def analyze_ac1_texture_stats(raw_bytes: Optional[bytes]) -> Tuple[Tuple[float, float, float], float, float, float]:
    """Return ((mean_r, mean_g, mean_b), chroma, median_alpha, max_alpha) in [0..1] for an AC1 texture."""
    if not raw_bytes:
        return ((0.5, 0.5, 0.5), 0.0, 1.0, 1.0)
    try:
        im = _open_image_fast(raw_bytes, target_max_dim=128).convert("RGBA")
        if max(im.width, im.height) > 128:
            im = _thumbnail_rgba_straight(im, 128, Image.Resampling.BILINEAR)
        arr = np.asarray(im, dtype=np.float32) / 255.0
        rgb = arr[:, :, :3]
        a = arr[:, :, 3]
        # Prefer visible/non-black pixels so UV padding doesn't distort lens color
        lum = rgb.max(axis=2)
        vis = lum > 0.04
        if int(np.count_nonzero(vis)) >= 16:
            mr = float(rgb[:, :, 0][vis].mean())
            mg = float(rgb[:, :, 1][vis].mean())
            mb = float(rgb[:, :, 2][vis].mean())
        else:
            mr, mg, mb = float(rgb[:, :, 0].mean()), float(rgb[:, :, 1].mean()), float(rgb[:, :, 2].mean())
        chroma = float(max(mr, mg, mb) - min(mr, mg, mb))
        return ((mr, mg, mb), chroma, float(np.median(a)), float(a.max()))
    except Exception:
        return ((0.5, 0.5, 0.5), 0.0, 1.0, 1.0)


def image_to_evo_texture(
    img: Image.Image,
    is_srgb: bool = True,
    max_dim: int = 1024,
    generate_mips: bool = True,
    source_name: str = "",
) -> ConvertedTexture:
    """Convert any PIL Image to a 64KB linear-tiled BGRA8 AC EVO .texture + .texturemips pair."""
    rgba = img.convert("RGBA")
    tw = _next_pow2_clamped(rgba.width, max_dim=max_dim)
    th = _next_pow2_clamped(rgba.height, max_dim=max_dim)
    if (tw, th) != rgba.size:
        rgba = _resize_rgba_straight(rgba, (tw, th), Image.Resampling.LANCZOS)

    mips: List[np.ndarray] = []
    cur = rgba
    while True:
        arr = np.asarray(cur, dtype=np.uint8)
        # Convert RGBA -> BGRA (matches Kunos PixelFormat_B8G8R8A8UNorm / Srgb)
        bgra = np.ascontiguousarray(arr[:, :, [2, 1, 0, 3]])
        mips.append(bgra)
        if not generate_mips or (cur.width == 1 and cur.height == 1):
            break
        nw = max(1, cur.width // 2)
        nh = max(1, cur.height // 2)
        cur = _resize_rgba_straight(cur, (nw, nh), Image.Resampling.BOX)

    evo_fmt = PIXEL_FORMAT_B8G8R8A8_UNORM_SRGB if is_srgb else PIXEL_FORMAT_B8G8R8A8_UNORM
    mips_bytes, tiling = _tile_rgba_or_bgra_mips(mips, evo_fmt)
    meta_bytes = _build_texture_metadata(tw, th, len(mips), evo_fmt, tiling, source_name=source_name)
    return ConvertedTexture(
        texture_meta_bytes=meta_bytes,
        texture_mips_bytes=mips_bytes,
        width=tw,
        height=th,
        mip_levels=len(mips),
        pixel_format=evo_fmt,
    )


def _try_decode_uncompressed_dds(raw: bytes, target_max_dim: int = 0) -> Optional[Image.Image]:
    """Fast NumPy decoder for uncompressed 24/32-bit DDPF_RGB DDS textures.

    Pillow's pure-Python DdsImagePlugin takes 30-40s on a single 4096x4096
    uncompressed RGBA8888 DDS, whereas NumPy decodes it in ~10ms.
    """
    if len(raw) < 128 or raw[:4] != b"DDS ":
        return None
    hdr_size, _flags, height, width, _pitch, _depth, _mips = struct.unpack_from("<7I", raw, 4)
    if hdr_size != 124 or width < 1 or height < 1 or width > 16384 or height > 16384:
        return None
    pf_size, pf_flags, fourcc, bpp, r_mask, g_mask, b_mask, a_mask = struct.unpack_from("<II4s5I", raw, 76)
    if pf_size != 32 or not (pf_flags & 0x40) or fourcc != b"\x00\x00\x00\x00" or bpp not in (24, 32):
        return None
    ch = bpp // 8
    nbytes = width * height * ch
    if 128 + nbytes > len(raw):
        return None

    arr = np.frombuffer(raw, dtype=np.uint8, count=nbytes, offset=128).reshape(height, width, ch)
    # Fast box-downsample large textures before channel swizzle & PIL conversion
    if target_max_dim > 0:
        while (arr.shape[0] >= target_max_dim * 2 or arr.shape[1] >= target_max_dim * 2) and arr.shape[0] >= 2 and arr.shape[1] >= 2:
            h2 = arr.shape[0] // 2
            w2 = arr.shape[1] // 2
            arr = arr[: h2 * 2, : w2 * 2, :].reshape(h2, 2, w2, 2, ch).astype(np.uint16).mean(axis=(1, 3)).astype(np.uint8)

    if ch == 4:
        if r_mask == 0x00FF0000 and g_mask == 0x0000FF00 and b_mask == 0x000000FF:
            rgba = np.ascontiguousarray(arr[:, :, [2, 1, 0, 3]])
            if a_mask == 0:
                rgba[:, :, 3] = 255
            return Image.fromarray(rgba, mode="RGBA")
        if r_mask == 0x000000FF and g_mask == 0x0000FF00 and b_mask == 0x00FF0000:
            rgba = np.ascontiguousarray(arr)
            if a_mask == 0:
                rgba = rgba.copy()
                rgba[:, :, 3] = 255
            return Image.fromarray(rgba, mode="RGBA")
        return None
    else:  # 24-bit
        if r_mask == 0x00FF0000 and g_mask == 0x0000FF00 and b_mask == 0x000000FF:
            rgb = np.ascontiguousarray(arr[:, :, ::-1])
            return Image.fromarray(rgb, mode="RGB")
        if r_mask == 0x000000FF and g_mask == 0x0000FF00 and b_mask == 0x00FF0000:
            return Image.fromarray(np.ascontiguousarray(arr), mode="RGB")
        return None


def _open_image_fast(raw_bytes: bytes, target_max_dim: int = 0) -> Image.Image:
    """Decode any AC1 texture image quickly (NumPy fast-path for uncompressed DDS, else Pillow)."""
    fast = _try_decode_uncompressed_dds(raw_bytes, target_max_dim=target_max_dim)
    if fast is not None:
        return fast
    img = Image.open(io.BytesIO(raw_bytes))
    img.load()
    return img


def compose_aspect_preserving_thumbnail(
    img: Image.Image,
    size: int = 1024,
    vertical_bias: float = 0.48,
) -> Image.Image:
    """Place any aspect-ratio preview image (16:9, 16:10, 4:3, 21:9, 1:1) into a 1:1 square
    canvas without horizontal/vertical squishing, matching official AC EVO 1024x1024 thumbnails.

    AC EVO's vehicle selection UI renders car thumbnails with `background-size: cover` across
    aspect ratios from 1.28:1 (preset preview) to 1.92:1 (sidebar card). Uniformly fitting the
    preview into a 1:1 square and smoothly fading its border into a studio-matched backdrop
    guarantees zero aspect distortion, zero nose/tail cropping, and zero streak/seam artifacts.
    """
    src = img.convert("RGBA")
    sw, sh = src.size
    if sw <= 0 or sh <= 0:
        return Image.new("RGBA", (size, size), (24, 26, 30, 255))

    scale = min(size / float(sw), size / float(sh))
    fit_w = max(1, min(size, int(round(sw * scale))))
    fit_h = max(1, min(size, int(round(sh * scale))))
    fitted = src.resize((fit_w, fit_h), Image.Resampling.LANCZOS)

    if fit_w == size and fit_h == size:
        return fitted

    f_arr = np.asarray(fitted, dtype=np.float32)
    x0 = (size - fit_w) // 2
    y0 = int(round((size - fit_h) * max(0.0, min(1.0, vertical_bias))))
    x1 = x0 + fit_w
    y1 = y0 + fit_h

    # Estimate clean studio backdrop color from the outer corners/edges (robust to bright floor reflections)
    b_band = max(4, min(16, fit_h // 24))
    w_corner = max(8, fit_w // 6)
    top_samples = np.concatenate([
        f_arr[:b_band, :w_corner, :3].reshape(-1, 3),
        f_arr[:b_band, -w_corner:, :3].reshape(-1, 3),
    ], axis=0)
    bot_samples = np.concatenate([
        f_arr[-b_band:, :w_corner, :3].reshape(-1, 3),
        f_arr[-b_band:, -w_corner:, :3].reshape(-1, 3),
    ], axis=0)
    def _studio_edge_color(samples: np.ndarray) -> np.ndarray:
        # Use 25th-percentile darkest corner pixels and gently desaturate strong livery reflection tints
        c = np.percentile(samples, 25, axis=0)
        chroma = float(c.max() - c.min())
        if chroma > 10.0:
            lum = float(0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2])
            c = c * 0.25 + np.array([lum, lum, lum], dtype=np.float32) * 0.75
        return c

    top_col = _studio_edge_color(top_samples)
    bot_col = _studio_edge_color(bot_samples)

    # Build smooth vertical studio gradient matching top_col -> bot_col with subtle vignette at extreme edges
    canvas_arr = np.empty((size, size, 4), dtype=np.float32)
    canvas_arr[:, :, 3] = 255.0
    yy = np.arange(size, dtype=np.float32)

    # Top region [0..y0]: gently darken from 0.84*top_col at y=0 to 1.0*top_col at y=y0
    # Middle region [y0..y1]: linear transition top_col -> bot_col
    # Bottom region [y1..size]: gently darken from 1.0*bot_col at y=y1 to 0.78*bot_col at y=size-1
    row_colors = np.zeros((size, 3), dtype=np.float32)
    if y0 > 0:
        t_top = np.linspace(0.84, 1.0, y0, dtype=np.float32)[:, None]
        row_colors[:y0] = top_col[None, :] * t_top
    t_mid = np.linspace(0.0, 1.0, fit_h, dtype=np.float32)[:, None]
    row_colors[y0:y1] = top_col[None, :] * (1.0 - t_mid) + bot_col[None, :] * t_mid
    if y1 < size:
        t_bot = np.linspace(1.0, 0.78, size - y1, dtype=np.float32)[:, None]
        row_colors[y1:] = bot_col[None, :] * t_bot
    canvas_arr[:, :, :3] = np.clip(row_colors[:, None, :], 0.0, 255.0)

    # Cosine alpha feather along padded borders so floor reflections & studio borders dissolve invisibly
    alpha = np.ones((fit_h, fit_w), dtype=np.float32)
    feather_y = max(8, min(32, fit_h // 14))
    feather_x = max(8, min(32, fit_w // 14))
    if y0 > 0:
        t = np.linspace(0.0, 1.0, feather_y, dtype=np.float32)
        ramp = 0.5 * (1.0 - np.cos(np.pi * t))
        alpha[:feather_y, :] = np.minimum(alpha[:feather_y, :], ramp[:, None])
    if y1 < size:
        t = np.linspace(0.0, 1.0, feather_y, dtype=np.float32)
        ramp = 0.5 * (1.0 - np.cos(np.pi * t))[::-1]
        alpha[-feather_y:, :] = np.minimum(alpha[-feather_y:, :], ramp[:, None])
    if x0 > 0:
        t = np.linspace(0.0, 1.0, feather_x, dtype=np.float32)
        ramp = 0.5 * (1.0 - np.cos(np.pi * t))
        alpha[:, :feather_x] = np.minimum(alpha[:, :feather_x], ramp[None, :])
    if x1 < size:
        t = np.linspace(0.0, 1.0, feather_x, dtype=np.float32)
        ramp = 0.5 * (1.0 - np.cos(np.pi * t))[::-1]
        alpha[:, -feather_x:] = np.minimum(alpha[:, -feather_x:], ramp[None, :])

    # Alpha-composite crisp unstretched preview onto studio backdrop
    a3 = alpha[:, :, None]
    dst_slice = canvas_arr[y0:y1, x0:x1, :3]
    canvas_arr[y0:y1, x0:x1, :3] = f_arr[:, :, :3] * a3 + dst_slice * (1.0 - a3)
    return Image.fromarray(np.clip(canvas_arr, 0, 255).astype(np.uint8), mode="RGBA")


def make_car_thumbnail_texture(
    raw_bytes: bytes,
    size: int = 1024,
    source_name: str = "preview.jpg",
) -> ConvertedTexture:
    """Convert an AC1 car skin preview image into an unstretched 1024x1024 AC EVO thumbnail texture."""
    img = _open_image_fast(raw_bytes, target_max_dim=0)
    square = compose_aspect_preserving_thumbnail(img, size=size)
    return image_to_evo_texture(
        square,
        is_srgb=True,
        max_dim=size,
        generate_mips=True,
        source_name=source_name,
    )


def convert_raw_texture(
    raw_bytes: bytes,
    is_srgb: bool = True,
    max_dim: int = 1024,
    source_name: str = "",
    rgb_scale: float = 1.0,
) -> ConvertedTexture:
    """Convert raw AC1 texture bytes (DDS, PNG, JPG, TGA) to AC EVO .texture + .texturemips."""
    # Fast direct-copy path for BC1 / BC3 / BC4 / BC5 DDS (only when no RGB brightness scaling needed)
    if rgb_scale >= 0.99:
        direct = _try_parse_direct_bc_dds(raw_bytes, is_srgb=is_srgb)
        if direct is not None:
            return direct

    # Decode via fast uncompressed-DDS NumPy path or Pillow
    try:
        img = _open_image_fast(raw_bytes, target_max_dim=max_dim)
    except Exception:
        # Safe solid neutral fallback so a corrupt texture never aborts conversion
        fill = (128, 128, 255, 255) if not is_srgb else (180, 180, 180, 255)
        img = Image.new("RGBA", (16, 16), fill)
    if rgb_scale < 0.99:
        arr = np.asarray(img.convert("RGBA"), dtype=np.float32)
        arr[:, :, :3] = np.clip(arr[:, :, :3] * float(rgb_scale), 0.0, 255.0)
        img = Image.fromarray(arr.astype(np.uint8), mode="RGBA")
    return image_to_evo_texture(img, is_srgb=is_srgb, max_dim=max_dim, generate_mips=True, source_name=source_name)


def is_flat_normal_map(raw_bytes: bytes) -> bool:
    """Return True if raw_bytes decodes to a nearly uniform flat normal map (e.g. FLAT_NM.dds)."""
    try:
        img = _open_image_fast(raw_bytes, target_max_dim=64).convert("RGB")
        if img.width > 128 or img.height > 128:
            img = img.resize((64, 64), Image.Resampling.BILINEAR)
        arr = np.asarray(img, dtype=np.float32)
        if float(arr.std()) < 3.0:
            mean_b = float(arr[:, :, 2].mean())
            if mean_b > 200.0:
                return True
    except Exception:
        pass
    return False


def bake_ac1_detail_albedo_image(
    diff_raw: bytes,
    detail_raw: bytes,
    max_dim: int = 1024,
    is_paint: bool = False,
    rgb_scale: float = 1.0,
) -> Optional[Image.Image]:
    """Composite AC1 txDiffuse + txDetail into a straight-alpha PIL RGBA Image using AC1 ksPerPixelMultiMap:
      final_rgb = lerp(diff_rgb * detail_rgb, diff_rgb, diff_alpha)
    Shared by both AC EVO material conversion and native AC1 3D Showroom preview.
    """
    try:
        d_img = _open_image_fast(diff_raw, target_max_dim=max_dim).convert("RGBA")
        det_img = _open_image_fast(detail_raw, target_max_dim=128).convert("RGBA")
        if det_img.width > 128 or det_img.height > 128:
            det_img = _thumbnail_rgba_straight(det_img, 128, Image.Resampling.BILINEAR)
    except Exception:
        return None

    tw = _next_pow2_clamped(d_img.width, max_dim=max_dim)
    th = _next_pow2_clamped(d_img.height, max_dim=max_dim)
    if (tw, th) != d_img.size:
        d_img = _resize_rgba_straight(d_img, (tw, th), Image.Resampling.LANCZOS)

    d_arr = np.asarray(d_img, dtype=np.float32) / 255.0
    det_arr = np.asarray(det_img, dtype=np.float32) / 255.0
    # Compute mean color of the tiled detail texture (avoids moire/aliasing from 50x tiling!)
    det_mean = det_arr[:, :, :3].mean(axis=(0, 1))  # shape (3,)

    diff_rgb = d_arr[:, :, :3]
    diff_a = d_arr[:, :, 3:4]

    if is_paint:
        # Normalize AO map so bright panels preserve full skin paint color (e.g. Rosso Corsa red)
        # Skip gain boost if diff_rgb already contains a full-color multi-tone racing livery!
        chroma_d = float(np.abs(diff_rgb[:, :, 0] - diff_rgb[:, :, 1]).mean() + np.abs(diff_rgb[:, :, 1] - diff_rgb[:, :, 2]).mean())
        p95 = float(np.percentile(diff_rgb.max(axis=2), 95))
        if chroma_d < 0.08 and p95 > 0.15:
            ao_gain = 1.0 / max(0.55, p95)
            ao_rgb = np.clip(diff_rgb * min(ao_gain, 1.85), 0.0, 1.0)
        else:
            ao_rgb = diff_rgb
        tinted = ao_rgb * det_mean[None, None, :]
        out_rgb = tinted * (1.0 - diff_a) + diff_rgb * diff_a
        out_a = np.ones_like(diff_a)
    else:
        # Detect AC1 grayscale AO maps (e.g. INT_leather_AO.dds) baked with dark leather/fabric detail:
        # normalizing AO highlights and avoiding double-darkening prevents crushed pitch-black cockpits.
        chroma = float(np.abs(diff_rgb[:, :, 0] - diff_rgb[:, :, 1]).mean() + np.abs(diff_rgb[:, :, 1] - diff_rgb[:, :, 2]).mean())
        is_ao_like = (chroma < 0.04) and (float(diff_a.mean()) < 0.15)
        if is_ao_like:
            # Measure non-black mapped UV pixels (exclude black padding gutters!)
            lum = diff_rgb.max(axis=2)
            mapped = lum[lum > 0.04]
            p95 = float(np.percentile(mapped, 95)) if len(mapped) > 32 else float(np.percentile(lum, 95))
            ao_gain = (1.0 / max(0.55, p95)) if p95 > 0.15 else 1.0
            ao_rgb = np.clip(diff_rgb * min(ao_gain, 1.80), 0.0, 1.0)
            # Lift dark detail mean gently so sRGB->linear doesn't crush charcoal leather to zero
            det_eff = np.maximum(det_mean, 0.24) if float(det_mean.max()) < 0.45 else det_mean
            tinted = ao_rgb * det_eff[None, None, :]
            out_rgb = tinted * (1.0 - diff_a) + diff_rgb * diff_a
        else:
            tinted = diff_rgb * det_mean[None, None, :]
            out_rgb = tinted * (1.0 - diff_a) + diff_rgb * diff_a
        out_a = np.ones_like(diff_a)

    if rgb_scale < 0.99:
        out_rgb = np.clip(out_rgb * float(rgb_scale), 0.0, 1.0)

    rgba_u8 = np.concatenate(
        [np.clip(out_rgb * 255.0, 0, 255), np.clip(out_a * 255.0, 0, 255)], axis=-1
    ).astype(np.uint8)
    return Image.fromarray(rgba_u8, mode="RGBA")


def bake_ac1_detail_albedo(
    diff_raw: bytes,
    detail_raw: bytes,
    max_dim: int = 1024,
    is_paint: bool = False,
    source_name: str = "",
    rgb_scale: float = 1.0,
) -> ConvertedTexture:
    """Composite AC1 txDiffuse + txDetail into an AC EVO sRGB texture."""
    out_img = bake_ac1_detail_albedo_image(
        diff_raw, detail_raw, max_dim=max_dim, is_paint=is_paint, rgb_scale=rgb_scale
    )
    if out_img is None:
        return convert_raw_texture(diff_raw, is_srgb=True, max_dim=max_dim, source_name=source_name, rgb_scale=rgb_scale)
    return image_to_evo_texture(out_img, is_srgb=True, max_dim=max_dim, generate_mips=True, source_name=source_name)


def extract_alpha_mask_texture(
    raw_bytes: bytes,
    rgb_fill: Tuple[int, int, int] = (12, 12, 12),
    max_dim: int = 512,
    source_name: str = "",
) -> ConvertedTexture:
    """Create a dark albedo + alpha mask texture from an AC1 texture whose alpha holds cutout opacity
    (e.g. normal-mapped grille textures where RGB is lavender normal data and ksDiffuse == 0)."""
    try:
        img = _open_image_fast(raw_bytes, target_max_dim=max_dim).convert("RGBA")
        arr = np.asarray(img, dtype=np.uint8).copy()
        arr[:, :, 0] = rgb_fill[0]
        arr[:, :, 1] = rgb_fill[1]
        arr[:, :, 2] = rgb_fill[2]
        out_img = Image.fromarray(arr, mode="RGBA")
    except Exception:
        out_img = Image.new("RGBA", (16, 16), (*rgb_fill, 255))
    return image_to_evo_texture(out_img, is_srgb=True, max_dim=max_dim, generate_mips=True, source_name=source_name)


def extract_opacity_mask_texture(
    raw_bytes: bytes,
    max_dim: int = 1024,
    source_name: str = "",
) -> Optional[ConvertedTexture]:
    """Extract the ALPHA channel of an AC1 RGBA texture into a single-channel-compatible grayscale
    linear texture (R=G=B=alpha, A=255) for AC EVO `Base_OpacityMap`.

    Official Kunos `*_AT.texture` maps are BC4UNorm (read from `.r`, NOT `.a`). Passing an RGB
    albedo texture directly into `Base_OpacityMap` makes black dial backgrounds transparent and
    transparent light-colored margins opaque. Returns `None` when the source has no transparency.
    """
    try:
        img = _open_image_fast(raw_bytes, target_max_dim=max_dim).convert("RGBA")
        arr = np.asarray(img, dtype=np.uint8)
        alpha = arr[:, :, 3]
        if int(alpha.min()) >= 250:
            return None
        mask = np.stack([alpha, alpha, alpha, np.full_like(alpha, 255)], axis=-1)
        out_img = Image.fromarray(mask, mode="RGBA")
    except Exception:
        return None
    return image_to_evo_texture(out_img, is_srgb=False, max_dim=max_dim, generate_mips=True, source_name=source_name)


def make_emissive_texture(
    raw_bytes: Optional[bytes],
    emissive_rgb: Tuple[float, float, float],
    max_dim: int = 1024,
    use_alpha_mask: bool = False,
    lift_dark_rgb: bool = False,
    source_name: str = "",
) -> ConvertedTexture:
    """Build an sRGB `Base_EmissiveMap` texture matching Kunos `*_E.texture` conventions.

    `UberVehicleInteriorMaterial` drives self-illumination via `Base_HasEmissiveMap=1` +
    `Base_EmissiveMap` * `Base_EmissiveIntensity`.
    """
    r, g, b = float(emissive_rgb[0]), float(emissive_rgb[1]), float(emissive_rgb[2])
    peak = max(r, g, b, 1e-4)
    tint = np.array([max(0.0, r / peak), max(0.0, g / peak), max(0.0, b / peak)], dtype=np.float32)

    if raw_bytes is None:
        rgba = (
            int(round(min(1.0, tint[0]) * 255.0)),
            int(round(min(1.0, tint[1]) * 255.0)),
            int(round(min(1.0, tint[2]) * 255.0)),
            255,
        )
        return make_solid_texture(rgba, is_srgb=True, size=16)

    try:
        img = _open_image_fast(raw_bytes, target_max_dim=max_dim).convert("RGBA")
        arr = np.asarray(img, dtype=np.float32) / 255.0
    except Exception:
        rgba = (
            int(round(min(1.0, tint[0]) * 255.0)),
            int(round(min(1.0, tint[1]) * 255.0)),
            int(round(min(1.0, tint[2]) * 255.0)),
            255,
        )
        return make_solid_texture(rgba, is_srgb=True, size=16)

    rgb = arr[:, :, :3]
    alpha = arr[:, :, 3:4]
    has_real_alpha = float(alpha.min()) < 0.96

    if lift_dark_rgb:
        # AC1 lights.ini turns on backlit dial ticks & needles whose diffuse albedo can be medium/dark grey
        base_lum = np.maximum(rgb, 0.72)
        out_rgb = base_lum * tint[None, None, :]
        if use_alpha_mask and has_real_alpha:
            out_rgb = out_rgb * alpha
    else:
        # Preserve black screen backgrounds (e.g. INT_LCD.dds) while keeping bright glyphs/graphics glowing
        if float(rgb.max()) < 0.15:
            out_rgb = np.ones_like(rgb) * tint[None, None, :]
        else:
            out_rgb = rgb * tint[None, None, :]
        if use_alpha_mask and has_real_alpha:
            out_rgb = out_rgb * alpha

    out_u8 = np.concatenate(
        [np.clip(out_rgb * 255.0, 0.0, 255.0), np.full((arr.shape[0], arr.shape[1], 1), 255.0, dtype=np.float32)],
        axis=-1,
    ).astype(np.uint8)
    return image_to_evo_texture(
        Image.fromarray(out_u8, mode="RGBA"),
        is_srgb=True,
        max_dim=max_dim,
        generate_mips=True,
        source_name=source_name,
    )


def split_ac1_txmaps(raw_bytes: bytes, max_dim: int = 1024) -> Tuple[ConvertedTexture, ConvertedTexture]:
    """Split an AC1 txMaps texture (R=Specular, G=Gloss/Shininess, B=Reflection) into
    (roughness_texture, metalness_texture) in AC EVO PBR space."""
    try:
        img = _open_image_fast(raw_bytes, target_max_dim=max_dim).convert("RGB")
        if img.width > max_dim or img.height > max_dim:
            img = img.resize((_next_pow2_clamped(img.width, max_dim), _next_pow2_clamped(img.height, max_dim)), Image.Resampling.BILINEAR)
        arr = np.asarray(img, dtype=np.float32) / 255.0
    except Exception:
        arr = np.full((16, 16, 3), 0.5, dtype=np.float32)

    spec_r = arr[:, :, 0]
    gloss_g = arr[:, :, 1]
    refl_b = arr[:, :, 2]

    # AC1 Gloss (G) -> PBR Roughness = clamp(1 - sqrt(gloss) * 0.78, 0.20, 0.96)
    # (Floor >= 0.20 prevents D3D12 GGX specular fireflies on grazing curved panels)
    rough = np.clip(1.0 - np.sqrt(np.clip(gloss_g, 0.0, 1.0)) * 0.78, 0.20, 0.96)
    # AC1 Specular/Reflection -> PBR Metalness proxy
    metal = np.clip(np.maximum(spec_r * 0.45, refl_b * 0.70) - 0.18, 0.0, 0.78)

    r_u8 = (rough * 255.0).astype(np.uint8)
    m_u8 = (metal * 255.0).astype(np.uint8)
    r_img = Image.fromarray(np.stack([r_u8, r_u8, r_u8, np.full_like(r_u8, 255)], axis=-1), mode="RGBA")
    m_img = Image.fromarray(np.stack([m_u8, m_u8, m_u8, np.full_like(m_u8, 255)], axis=-1), mode="RGBA")

    return (
        image_to_evo_texture(r_img, is_srgb=False, max_dim=max_dim),
        image_to_evo_texture(m_img, is_srgb=False, max_dim=max_dim),
    )


def make_solid_texture(rgba: Tuple[int, int, int, int], is_srgb: bool = True, size: int = 16) -> ConvertedTexture:
    """Create a small solid-color tiled AC EVO texture."""
    img = Image.new("RGBA", (size, size), rgba)
    return image_to_evo_texture(img, is_srgb=is_srgb, max_dim=size, generate_mips=False)
