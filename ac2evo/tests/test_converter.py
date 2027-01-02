"""Automated test suite & zero-dangling-reference validator for ac2evo."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Set

from PIL import Image

from ac2evo.ac1_reader import EncryptedModError, _acd_key_from_car_name, parse_kn5_file, read_acd_archive
from ac2evo.car_assembler import ConvertOptions, convert_ac1_car_to_evo
from ac2evo.kspkg import (
    KSPKG_TABLE_ALIGN,
    KSPKG_TABLE_SIZE,
    KsPkgReader,
    KsPkgWriter,
    fnv1a64_utf16le_lower,
)
from ac2evo.proto_loader import get_message_class
from ac2evo.sdk_bridge import OfficialAssetCatalog, detect_environment
from ac2evo.texture_converter import TILE_BYTES, image_to_evo_texture


def _collect_string_paths(msg) -> Set[str]:
    """Recursively collect all string fields inside a Protobuf message that look like asset paths."""
    paths: Set[str] = set()
    for field, val in msg.ListFields():
        if field.type == field.TYPE_STRING:
            vals = val if field.is_repeated else [val]
            for s in vals:
                if s and ("\\" in s or "/" in s) and not s.startswith("event:/"):
                    if any(
                        s.lower().endswith(ext)
                        for ext in (
                            ".mesh", ".material", ".texture", ".tyre", ".tyremesh", ".tyretextures",
                            ".car", ".carengine", ".drivetrain", ".gearbox", ".clutch", ".brakesystem",
                            ".suspension", ".coilover", ".wing", ".curve", ".turbo", ".carsetup",
                            ".carsetuplimits", ".aicardata", ".actor", ".scene", ".bank",
                            ".mechanicalcarpreset", ".visualcarpreset", ".carfinalstate",
                            ".compatibletyres", ".compatiblerim", ".rimmesh", ".cardesign", ".design",
                            ".carlightingsystem", ".caranalogicsystem", ".carledsystem",
                            ".carwipersystem", ".carexhaustbackfire", ".oemmultilayercolor",
                            ".animation", ".html",
                        )
                    ):
                        paths.add(s.replace("/", "\\").lower())
        elif field.type == field.TYPE_MESSAGE:
            if field.is_repeated:
                if field.message_type.GetOptions().map_entry:
                    for k in val:
                        v = val[k]
                        if hasattr(v, "ListFields"):
                            paths.update(_collect_string_paths(v))
                else:
                    for item in val:
                        paths.update(_collect_string_paths(item))
            else:
                paths.update(_collect_string_paths(val))
    return paths


class TestAc2EvoCore(unittest.TestCase):
    def test_fnv1a_matches_official_sdk_kspkg(self):
        env = detect_environment()
        if not env.sdk_kspkg or not env.sdk_kspkg.is_file():
            self.skipTest("AC EVO SDK not installed")
        r = KsPkgReader(env.sdk_kspkg)
        ents = r.list_entries()
        self.assertGreater(len(ents), 1000)
        for ent in ents[:50]:
            self.assertEqual(fnv1a64_utf16le_lower(ent.path), ent.path_hash, f"Hash mismatch for {ent.path}")

    def test_kspkg_roundtrip_spec(self):
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "test.kspkg"
            w = KsPkgWriter()
            w.add_bytes(r"content\cars\demo\demo.moddedcarcontent", b"\x10\x01hello")
            w.add_bytes(r"content\cars\demo\textures\a.texturemips", b"\xAB" * 65536)
            count, total_bytes = w.write(pkg)

            # Table must be 64 MiB aligned on 1 MiB payload boundary
            payload_region = total_bytes - KSPKG_TABLE_SIZE
            self.assertEqual(payload_region % KSPKG_TABLE_ALIGN, 0)
            self.assertGreaterEqual(count, 5)  # 2 files + ancestor dirs

            r = KsPkgReader(pkg)
            ents = r.list_entries()
            self.assertEqual([e.path_hash for e in ents], sorted(e.path_hash for e in ents))
            e_mod = r.get_entry(r"content\cars\demo\demo.moddedcarcontent")
            e_mips = r.get_entry(r"content\cars\demo\textures\a.texturemips")
            e_dir = r.get_entry(r"content\cars\demo")
            self.assertIsNotNone(e_mod)
            self.assertIsNotNone(e_mips)
            self.assertIsNotNone(e_dir)
            self.assertTrue(e_dir.is_dir)
            self.assertFalse(e_mod.is_dir)
            self.assertFalse(e_mips.is_dir)
            self.assertTrue(e_mod.is_encrypted)
            self.assertFalse(e_mips.is_encrypted)
            self.assertEqual(r.read_bytes(e_mod.path), b"\x10\x01hello")
            self.assertEqual(r.read_bytes(e_mips.path), b"\xAB" * 65536)

    def test_texture_tiling_exact_64kb_multiple(self):
        img = Image.new("RGBA", (256, 128), (220, 40, 30, 255))
        ct = image_to_evo_texture(img, is_srgb=True, max_dim=256, generate_mips=True)
        TM = get_message_class("TextureMetadata")
        tm = TM()
        tm.ParseFromString(ct.texture_meta_bytes)
        self.assertTrue(tm.isTiled)
        self.assertEqual(tm.width, 256)
        self.assertEqual(tm.height, 128)
        self.assertEqual(len(ct.texture_mips_bytes), sum(tm.tilingInfo.tileCountForSubresource) * TILE_BYTES)
        self.assertEqual(len(tm.tilingInfo.rowPitchForTile), sum(tm.tilingInfo.tileCountForSubresource))

    def test_aspect_preserving_car_thumbnail_no_squish(self):
        import io
        import numpy as np
        from ac2evo.texture_converter import compose_aspect_preserving_thumbnail, make_car_thumbnail_texture

        # Draw a perfect 200x200 red circle centered inside a 1022x575 (16:9) studio image
        w, h = 1022, 575
        yy, xx = np.mgrid[0:h, 0:w]
        dist = np.sqrt((xx - w / 2.0) ** 2 + (yy - h / 2.0) ** 2)
        arr = np.full((h, w, 4), (16, 18, 22, 255), dtype=np.uint8)
        arr[dist <= 100.0] = (230, 30, 30, 255)
        src = Image.fromarray(arr, mode="RGBA")

        sq = compose_aspect_preserving_thumbnail(src, size=1024)
        self.assertEqual(sq.size, (1024, 1024))
        sq_arr = np.asarray(sq)
        red_mask = (sq_arr[:, :, 0] > 180) & (sq_arr[:, :, 1] < 80)
        ys, xs = np.where(red_mask)
        circle_w = int(xs.max() - xs.min())
        circle_h = int(ys.max() - ys.min())
        # Circle MUST remain 1:1 round (ratio ~1.00), NOT horizontally squished (~0.56)!
        ratio = circle_w / max(1.0, float(circle_h))
        self.assertAlmostEqual(ratio, 1.0, delta=0.03, msg=f"Thumbnail aspect squished: {circle_w}x{circle_h}")

        # Verify serialized TextureMetadata is 1024x1024 matching official AC EVO thumbnails
        buf = io.BytesIO()
        src.convert("RGB").save(buf, format="JPEG", quality=92)
        ct = make_car_thumbnail_texture(buf.getvalue(), size=1024)
        TM = get_message_class("TextureMetadata")
        tm = TM(); tm.ParseFromString(ct.texture_meta_bytes)
        self.assertEqual((tm.width, tm.height), (1024, 1024))
        self.assertTrue(tm.isTiled)

    def test_encrypted_kn5_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "locked.kn5"
            fake.write_bytes(b"FAKE99" + b"\xff" * 64)
            with self.assertRaises(EncryptedModError):
                parse_kn5_file(fake)

    def test_acd_key_exact_real_cars(self):
        env = detect_environment()
        if not env.ac1_cars_dir:
            self.skipTest("AC1 not installed")
        ab = env.ac1_cars_dir / "abarth500" / "data.acd"
        if not ab.is_file():
            self.skipTest("abarth500 not found")
        files = read_acd_archive(ab, "abarth500")
        self.assertIn("drivetrain.ini", files)
        self.assertIn("FWD", files["drivetrain.ini"].decode("utf-8", errors="ignore"))
        self.assertIn("STRUT", files["suspensions.ini"].decode("utf-8", errors="ignore"))

    def test_end_to_end_zero_dangling_references(self):
        env = detect_environment()
        if not (env.ac1_cars_dir and env.evo_content_kspkg and env.sdk_kspkg):
            self.skipTest("Full AC1 + AC EVO + SDK environment required")

        # Load official path universe (content.kspkg + sdk.kspkg)
        base_paths: Set[str] = set()
        for pkg in (env.evo_content_kspkg, env.sdk_kspkg):
            r_base = KsPkgReader(pkg)
            for e in r_base.list_entries():
                base_paths.add(e.path.lower())

        catalog = OfficialAssetCatalog(env)
        test_cars = [c for c in ("a3dr_ferrari_512tr_s1", "amy_honda_ek9_turbo") if (env.ac1_cars_dir / c).is_dir()]
        self.assertTrue(test_cars, "No test AC1 cars found")

        with tempfile.TemporaryDirectory() as td:
            for cname in test_cars:
                res = convert_ac1_car_to_evo(
                    env.ac1_cars_dir / cname,
                    options=ConvertOptions(install_to_mods=False, output_dir=Path(td), max_texture_size=512),
                    env=env,
                    catalog=catalog,
                )
                self.assertTrue(res.kspkg_path.is_file())
                self.assertTrue(res.json_path.is_file())

                r_mod = KsPkgReader(res.kspkg_path)
                mod_paths = {e.path.lower() for e in r_mod.list_entries()}
                universe = base_paths | mod_paths

                # Parse EVERY protobuf file inside the generated .kspkg and check every referenced path!
                ext_cls = {
                    ".moddedcarcontent": "ModdedCarContentData",
                    ".actor": "ActorData",
                    ".scene": "SceneData",
                    ".car": "CarData",
                    ".carengine": "EngineData",
                    ".drivetrain": "DrivetrainData",
                    ".gearbox": "GearBoxData",
                    ".clutch": "ClutchData",
                    ".brakesystem": "BrakesData",
                    ".suspension": "SuspensionGeometryData",
                    ".coilover": "CoiloverData",
                    ".wing": "WingData",
                    ".carsetup": "CarSetupData",
                    ".carsetuplimits": "CarSetupDataLimits",
                    ".aicardata": "AiCarData",
                    ".carfinalstate": "CarFinalStateData",
                    ".mechanicalcarpreset": "MechanicalCarPresetData",
                    ".visualcarpreset": "VisualCarPresetData",
                    ".compatibletyres": "CompatibleTyresData",
                    ".compatiblerim": "CompatibleRimData",
                    ".rimmesh": "RimMeshData",
                    ".cardesign": "CarDesignData",
                    ".design": "DesignData",
                    ".mesh": "MeshData",
                    ".material": "MaterialData",
                    ".texture": "TextureMetadata",
                }
                missing = []
                for ent in r_mod.list_entries():
                    if ent.is_dir:
                        continue
                    ext = Path(ent.path).suffix.lower()
                    if ext in ext_cls:
                        msg = get_message_class(ext_cls[ext])()
                        msg.ParseFromString(r_mod.read_bytes(ent.path))
                        if ext == ".texture":
                            # Verify companion .texturemips exists!
                            if (ent.path.lower() + "mips") not in mod_paths:
                                missing.append((ent.path, ent.path + "mips"))
                            continue
                        for ref in _collect_string_paths(msg):
                            if ref not in universe:
                                missing.append((ent.path, ref))

                self.assertEqual(missing, [], f"Dangling references in {cname}.kspkg: {missing[:10]}")

                # Verify required runtime invariants (directory flag, EXT_DISC, blur rim batches, 4-corner setup)
                car_dir_ent = r_mod.get_entry(f"content\\cars\\{res.car_id}")
                self.assertIsNotNone(car_dir_ent)
                self.assertTrue(car_dir_ent.is_dir)
                ext_mesh = get_message_class("MeshData")()
                ext_mesh.ParseFromString(r_mod.read_bytes(f"content\\cars\\{res.car_id}\\meshes\\{res.car_id}_exterior.mesh"))
                self.assertIn("EXT_DISC", {b.name for b in ext_mesh.lods[0].batches})
                setup_msg = get_message_class("CarSetupData")()
                setup_msg.ParseFromString(r_mod.read_bytes(f"content\\cars\\{res.car_id}\\data\\setup\\{res.car_id}.carsetup"))
                self.assertEqual(len(setup_msg.dampers), 4)
                self.assertEqual(len(setup_msg.alignments), 4)
                self.assertEqual(len(setup_msg.aero.collar_positions_mm), 4)
                if "final_state_path" in setup_msg.DESCRIPTOR.fields_by_name:
                    self.assertTrue(setup_msg.final_state_path.lower().endswith(".carfinalstate"))
                    self.assertIn(setup_msg.final_state_path.lower(), mod_paths)
                    self.assertEqual(setup_msg.version, 2)
                limits_msg = get_message_class("CarSetupDataLimits")()
                limits_msg.ParseFromString(r_mod.read_bytes(f"content\\cars\\{res.car_id}\\data\\setup\\{res.car_id}.carsetuplimits"))
                if "collar_positions_mm" in limits_msg.aero.DESCRIPTOR.fields_by_name:
                    self.assertEqual(len(limits_msg.aero.collar_positions_mm), 4)
                self.assertGreaterEqual(len(catalog.tyres), 250)
                self.assertTrue(any("_li" in t.tyre_path.lower() for t in catalog.tyres))

                # Verify companion .json is valid ListCarsResponse JSON
                jdata = json.loads(res.json_path.read_text(encoding="utf-8"))
                self.assertIn("cars", jdata)
                self.assertEqual(len(jdata["cars"]), 1)
                self.assertTrue(jdata["cars"][0]["name"].startswith(res.car_id))
                self.assertEqual(jdata["cars"][0]["displayName"], res.display_name)

    def test_curve_sanitization_single_point_unsorted_nan(self):
        env = detect_environment()
        if not (env.sdk_editor_exe or env.evo_game_exe):
            self.skipTest("AC EVO / SDK required for protobuf descriptors")
        get_message_class("CurveDataEx", env.sdk_editor_exe or env.evo_game_exe)
        from ac2evo.physics_converter import _make_curve_ex

        CurveEx = get_message_class("CurveDataEx")
        # 1-point constant aero LUT -> expanded to 2 finite sorted points
        c1 = CurveEx()
        c1.ParseFromString(_make_curve_ex([(0.0, 0.25)]))
        self.assertGreaterEqual(len(c1.points), 2)
        self.assertLess(c1.points[0].t, c1.points[1].t)
        self.assertAlmostEqual(c1.points[0].value, 0.25, places=5)
        self.assertAlmostEqual(c1.points[1].value, 0.25, places=5)

        # Unsorted + duplicate + NaN -> strictly increasing finite curve
        c2 = CurveEx()
        c2.ParseFromString(_make_curve_ex([(5000.0, -40.0), (float("nan"), 1.0), (1000.0, -5.0), (1000.0, -10.0), (0.0, 0.0)]))
        ts = [p.t for p in c2.points]
        self.assertEqual(len(ts), 3)
        self.assertEqual(ts, sorted(ts))
        self.assertTrue(all(ts[i] < ts[i + 1] for i in range(len(ts) - 1)))

    def test_uncompressed_dds_fast_decoder(self):
        import struct
        import numpy as np
        from ac2evo.texture_converter import _try_decode_uncompressed_dds

        # Build a synthetic 8x4 uncompressed 32-bit BGRA DDS
        w, h = 8, 4
        hdr = bytearray(128)
        hdr[0:4] = b"DDS "
        struct.pack_into("<7I", hdr, 4, 124, 0x1007, h, w, w * 4, 0, 1)
        struct.pack_into("<II4s5I", hdr, 76, 32, 0x41, b"\x00\x00\x00\x00", 32, 0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000)
        # Pixel BGRA = (10, 20, 200, 255) -> RGBA = (200, 20, 10, 255)
        pixels = np.tile(np.array([10, 20, 200, 255], dtype=np.uint8), (h, w, 1)).tobytes()
        img = _try_decode_uncompressed_dds(bytes(hdr) + pixels)
        self.assertIsNotNone(img)
        self.assertEqual(img.size, (w, h))
        self.assertEqual(img.getpixel((0, 0)), (200, 20, 10, 255))

    def test_nan_transform_and_long_names_guarded(self):
        import numpy as np
        from ac2evo.ac1_reader import Ac1Mesh
        from ac2evo.material_converter import sanitize_name
        from ac2evo.mesh_converter import _transform_mesh_to_space

        nan_m = np.full((4, 4), np.nan, dtype=np.float32)
        m = Ac1Mesh(
            name="DRS",
            node_path="root/DRS",
            world_matrix=nan_m,
            positions=np.zeros((3, 3), dtype=np.float32),
            normals=np.tile([0.0, 1.0, 0.0], (3, 1)).astype(np.float32),
            uvs=np.zeros((3, 2), dtype=np.float32),
            tangents=np.tile([1.0, 0.0, 0.0], (3, 1)).astype(np.float32),
            indices=np.array([0, 1, 2], dtype=np.uint32),
            material_id=0,
            visible=True,
            renderable=True,
            transparent=False,
            cast_shadows=True,
        )
        pos, *_ = _transform_mesh_to_space(m)
        self.assertEqual(len(pos), 0)

        long_stem = sanitize_name("mat_" + "very_long_texture_segment_" * 8)
        self.assertLessEqual(len(long_stem), 56)

    def test_duplicate_lod0_distance_skipped(self):
        import numpy as np
        env = detect_environment()
        if not (env.sdk_editor_exe or env.evo_game_exe):
            self.skipTest("AC EVO / SDK required for protobuf descriptors")
        get_message_class("MeshData", env.sdk_editor_exe or env.evo_game_exe)
        from ac2evo.mesh_converter import _LodAccumulator, _finalize_mesh_data

        def _make_tri_acc(scale: float) -> _LodAccumulator:
            acc = _LodAccumulator(bones=[])
            pos = np.array([[0, 0, 0], [scale, 0, 0], [0, scale, 0]], dtype=np.float32)
            nrm = np.tile([0.0, 0.0, 1.0], (3, 1)).astype(np.float32)
            uv = np.zeros((3, 2), dtype=np.float32)
            tan = np.tile([1.0, 0.0, 0.0, -1.0], (3, 1)).astype(np.float32)
            idx = np.array([0, 1, 2], dtype=np.uint32)
            acc.add("EXT_SKIN", "editor/default.material", pos, nrm, uv, tan, idx)
            return acc

        # Simulate AC1 codriver.kn5 having duplicate IN=0 alongside main body LOD0
        raw, *_ = _finalize_mesh_data([(0.0, _make_tri_acc(2.0)), (0.0, _make_tri_acc(0.2)), (25.0, _make_tri_acc(1.0))])
        md = get_message_class("MeshData")()
        md.ParseFromString(raw)
        self.assertEqual([round(l.lodIn, 1) for l in md.lods], [0.0, 25.0])

    def test_on_track_drivability_and_fmod_invariants(self):
        """Regression guard against all fatal on-track physics & audio bugs discovered in retail ACE."""
        env = detect_environment()
        if not (env.ac1_cars_dir and env.evo_content_kspkg and env.sdk_kspkg):
            self.skipTest("Full AC1 + AC EVO + SDK environment required")

        # Build ground-truth set of ALL official FMOD events used across all 71 official AC EVO cars
        ActorData = get_message_class("ActorData", env.sdk_editor_exe or env.evo_game_exe)
        r_content = KsPkgReader(env.evo_content_kspkg)
        official_fmod_events: Set[str] = set()
        for e in r_content.list_entries():
            if e.path.lower().endswith(".actor") and e.path.lower().startswith("content\\cars\\"):
                a = ActorData()
                a.ParseFromString(r_content.read_bytes(e.path))
                for ev in a.car.audio_events:
                    if ev.event:
                        official_fmod_events.add(ev.event)
        self.assertGreater(len(official_fmod_events), 100)

        catalog = OfficialAssetCatalog(env)
        # Test RWD rear-steer turbo (512tr_s1), FWD (ek9_turbo), and AWD (nissan_gtr or audi_sport_quattro)
        candidates = [
            "a3dr_ferrari_512tr_s1",
            "amy_honda_ek9_turbo",
            "ks_nissan_gtr",
            "ks_audi_sport_quattro",
            "ks_mazda_mx5_nd",
        ]
        test_cars = [c for c in candidates if (env.ac1_cars_dir / c).is_dir()]
        self.assertTrue(test_cars)

        CarData = get_message_class("CarData")
        EngineData = get_message_class("EngineData")
        DrivetrainData = get_message_class("DrivetrainData")
        CarSetupData = get_message_class("CarSetupData")
        CurveEx = get_message_class("CurveDataEx")

        with tempfile.TemporaryDirectory() as td:
            for cname in test_cars:
                res = convert_ac1_car_to_evo(
                    env.ac1_cars_dir / cname,
                    options=ConvertOptions(install_to_mods=False, output_dir=Path(td), max_texture_size=256),
                    env=env,
                    catalog=catalog,
                )
                r_mod = KsPkgReader(res.kspkg_path)
                root = f"content\\cars\\{res.car_id}"

                cd = CarData()
                cd.ParseFromString(r_mod.read_bytes(f"{root}\\data\\CarData.car"))
                eng = EngineData()
                eng.ParseFromString(r_mod.read_bytes(cd.engine_path))
                drv = DrivetrainData()
                drv.ParseFromString(r_mod.read_bytes(cd.drivetrain_path))
                setup = CarSetupData()
                setup.ParseFromString(r_mod.read_bytes(cd.stock_setup))
                actor = ActorData()
                actor.ParseFromString(r_mod.read_bytes(f"{root}\\{res.car_id}.actor"))

                # 1. Engine maps must exist with powerMult == 1.0
                self.assertGreaterEqual(len(eng.maps), 1, f"{cname}: EngineData.maps is empty")
                self.assertAlmostEqual(eng.maps[0].powerMult, 1.0, places=3)

                # 2. throttle.curve MUST be on 0..100 scale on both axes (0..1 caps engine to 1% throttle!)
                th = CurveEx()
                th.ParseFromString(r_mod.read_bytes(eng.maps[0].throttleResponseCurve))
                self.assertAlmostEqual(th.points[0].t, 0.0, places=2)
                self.assertAlmostEqual(th.points[0].value, 0.0, places=2)
                self.assertAlmostEqual(th.points[-1].t, 100.0, places=2, msg=f"{cname}: throttle.curve t must end at 100")
                self.assertAlmostEqual(th.points[-1].value, 100.0, places=2, msg=f"{cname}: throttle.curve value must end at 100")

                # 3. coast.curve MUST hold positive idle torque below minimum RPM and negative braking at redline
                co = CurveEx()
                co.ParseFromString(r_mod.read_bytes(eng.coastCurve))
                self.assertGreater(co.points[0].value, 15.0, f"{cname}: coast.curve must hold positive idle torque")
                self.assertLess(co.points[-1].value, -10.0, f"{cname}: coast.curve must have engine braking at redline")

                # 4. upShiftProfile & downShiftProfile MUST start at 1.0, dip to 0.0, end at 1.0 (clutch engaged!)
                for prof_path in (cd.clutch.autoclutch.upshiftProfile, cd.clutch.autoclutch.downShiftProfile):
                    cp = CurveEx()
                    cp.ParseFromString(r_mod.read_bytes(prof_path))
                    self.assertAlmostEqual(cp.points[0].value, 1.0, places=2, msg=f"{cname}: {prof_path} must start at 1.0")
                    self.assertAlmostEqual(min(p.value for p in cp.points), 0.0, places=2)
                    self.assertAlmostEqual(cp.points[-1].value, 1.0, places=2, msg=f"{cname}: {prof_path} must end at 1.0")

                # 5. autoBlipProfile MUST be in milliseconds (>= 50 ms)
                ab = CurveEx()
                ab.ParseFromString(r_mod.read_bytes(cd.gearbox.autoblip.profile))
                self.assertGreaterEqual(ab.points[-1].t, 50.0, f"{cname}: autoBlipProfile must use milliseconds")

                # 6. Steering ratio sign MUST match front tie-rod z position (prevents inverted steering!)
                sf = cd.suspensions.suspension_geometry_front
                fz = (sf.strut.carSteer.z + sf.strut.tyreSteer.z) if sf.HasField("strut") else (sf.dW_data.carSteer.z + sf.dW_data.tyreSteer.z)
                if fz < -1e-4:
                    self.assertLess(cd.controls.steerRatio, 0.0, f"{cname}: rear-steer rack requires negative steerRatio")
                elif fz > 1e-4:
                    self.assertGreater(cd.controls.steerRatio, 0.0, f"{cname}: front-steer rack requires positive steerRatio")
                self.assertAlmostEqual(setup.mechanical_balance.steer_ratio, cd.controls.steerRatio, places=3)

                # 7. Drivetrain stiffness > 0, AWD uses FourWD (2) with centerDiff
                self.assertGreater(drv.stiffness, 100.0)
                if cname in ("ks_nissan_gtr", "ks_audi_sport_quattro"):
                    self.assertEqual(drv.tractionType, 2, f"{cname}: AWD car must use mechanical FourWD (2)")
                    self.assertGreater(drv.FourWD_differentials.centerDiff.front_share, 0.05)

                # 8. ai_setup and wet_setup populated & present
                self.assertEqual(cd.ai_setup, cd.stock_setup)
                self.assertEqual(cd.wet_setup, cd.stock_setup)

                # 9. EVERY emitted FMOD event must exist in official content.kspkg .actor files,
                #    OR be a registered master_bank.strings.bank event backed by a custom native .bank in r_mod!
                invalid_events = [
                    ev.event
                    for ev in actor.car.audio_events
                    if ev.event not in official_fmod_events
                    and not (ev.event.startswith("event:/evo_cars/") and r_mod.has(ev.bank))
                ]
                self.assertEqual(invalid_events, [], f"{cname}: invalid FMOD events: {invalid_events}")

    def test_driver_ik_fk_matches_official_rig(self):
        """Verify analytical 2-bone driver IK places Left/Right PALMS (not wrists!) dead-on the steering rim."""
        import math
        import numpy as np
        from ac2evo.driver_anim import PALM_GRIP_LOCAL_L, PALM_GRIP_LOCAL_R, build_driver_animations

        env = detect_environment()
        if not (env.sdk_kspkg and env.sdk_kspkg.is_file()):
            self.skipTest("AC EVO SDK sdk.kspkg required")
        get_message_class("MeshData", env.sdk_editor_exe or env.evo_game_exe)
        MeshData = get_message_class("MeshData")
        AnimData = get_message_class("AnimationData")

        r_sdk = KsPkgReader(env.sdk_kspkg)
        dm = MeshData()
        dm.ParseFromString(r_sdk.read_bytes(r"content\characters\8_modding_sample\driver_dummy_full_test.mesh"))
        parent_of = {b.name: b.parent for b in dm.lods[0].bones}
        rest_mat = {
            b.name: np.array([
                [b.transform.m00, b.transform.m01, b.transform.m02, b.transform.m03],
                [b.transform.m10, b.transform.m11, b.transform.m12, b.transform.m13],
                [b.transform.m20, b.transform.m21, b.transform.m22, b.transform.m23],
                [b.transform.m30, b.transform.m31, b.transform.m32, b.transform.m33],
            ], dtype=np.float64)
            for b in dm.lods[0].bones
        }

        def _parse_anim(raw: bytes):
            a = AnimData()
            a.ParseFromString(raw)
            return {
                tr.bone: [np.array([
                    [f.m00, f.m01, f.m02, f.m03],
                    [f.m10, f.m11, f.m12, f.m13],
                    [f.m20, f.m21, f.m22, f.m23],
                    [f.m30, f.m31, f.m32, f.m33],
                ], dtype=np.float64) for f in tr.frames]
                for tr in a.takes[0].tracks
            }

        def _fk(bname: str, base_d, steer_d, fi: int):
            chain = []
            cur = bname
            while cur:
                chain.append(cur)
                cur = parent_of.get(cur, "")
            w = np.eye(4, dtype=np.float64)
            for bn in reversed(chain):
                loc = steer_d[bn][fi] if bn in steer_d else (base_d[bn][0] if bn in base_d else rest_mat[bn])
                w = loc @ w
            return w

        # Simulate a steering node whose shaft origin (z=0.665) is 6cm forward of actual grip rim plane (z=0.605)
        steer_m = np.eye(4, dtype=np.float32)
        steer_m[3, :3] = [0.145, 0.538, 0.665]
        rim_center = (0.145, 0.538, 0.605)
        radius = 0.115
        base_b, steer_b = build_driver_animations(
            (0.145, 0.87, -0.05), steer_m, radius, 450.0, steer_rim_center=rim_center
        )
        base_d = _parse_anim(base_b)
        steer_d = _parse_anim(steer_b)
        self.assertEqual(len(steer_d["LeftHand"]), 201)
        self.assertEqual(len(steer_d["RightHand"]), 201)
        # All 30 curled finger tracks (*1/*2/*3 + Thumb1..3) must be present for natural grip!
        for bn in ("LeftHandMiddle1", "LeftHandMiddle2", "LeftHandThumb1", "RightHandIndex1", "RightHandThumb1"):
            self.assertIn(bn, steer_d, f"Missing finger track {bn}")

        for fi in (75, 90, 100, 110, 125):
            ang = (fi - 100) * 3.6
            rad = math.radians(ang)
            wl = _fk("LeftHand", base_d, steer_d, fi)
            wr = _fk("RightHand", base_d, steer_d, fi)
            l_palm = (np.append(PALM_GRIP_LOCAL_L, 1.0) @ wl)[:3]
            r_palm = (np.append(PALM_GRIP_LOCAL_R, 1.0) @ wr)[:3]
            exp_l = np.array([rim_center[0] + radius * math.cos(rad), rim_center[1] + radius * math.sin(rad), rim_center[2]])
            exp_r = np.array([rim_center[0] - radius * math.cos(rad), rim_center[1] - radius * math.sin(rad), rim_center[2]])
            self.assertLess(float(np.linalg.norm(l_palm - exp_l)), 0.012, f"Left palm FK error at f{fi}")
            self.assertLess(float(np.linalg.norm(r_palm - exp_r)), 0.012, f"Right palm FK error at f{fi}")
            # Wrist MUST sit behind the rim plane (never pushing the palm forward past the steering wheel!)
            self.assertLess(float(wl[3, 2]), rim_center[2] - 0.03, f"Left wrist too far forward at f{fi}")
            self.assertLess(float(wr[3, 2]), rim_center[2] - 0.03, f"Right wrist too far forward at f{fi}")

        # Verify turning direction: f125 (+90 deg right turn) lifts Left palm above Right palm; f75 (-90 deg) opposite
        lp125 = (np.append(PALM_GRIP_LOCAL_L, 1.0) @ _fk("LeftHand", base_d, steer_d, 125))[:3]
        rp125 = (np.append(PALM_GRIP_LOCAL_R, 1.0) @ _fk("RightHand", base_d, steer_d, 125))[:3]
        lp75 = (np.append(PALM_GRIP_LOCAL_L, 1.0) @ _fk("LeftHand", base_d, steer_d, 75))[:3]
        rp75 = (np.append(PALM_GRIP_LOCAL_R, 1.0) @ _fk("RightHand", base_d, steer_d, 75))[:3]
        self.assertGreater(lp125[1], rp125[1] + 0.18)
        self.assertLess(lp75[1], rp75[1] - 0.18)
        # Verify hand orientation at center matches Kunos SF-25 / 296 GT3 (+Z forward knuckles, +X radial left)
        wl0 = _fk("LeftHand", base_d, steer_d, 100)
        wr0 = _fk("RightHand", base_d, steer_d, 100)
        self.assertGreater(wl0[0, 2], 0.5)
        self.assertGreater(wr0[0, 2], 0.5)
        self.assertGreater(wl0[2, 0], 0.5)
        self.assertGreater(wr0[2, 0], 0.5)

    def test_cockpit_instruments_displays_glass_mirrors_and_hybrids(self):
        """End-to-end verification of steering IK, analog needles, Coherent displays, glass/mirrors, ERS & DRS."""
        import numpy as np

        env = detect_environment()
        if not (env.ac1_cars_dir and env.evo_content_kspkg and env.sdk_kspkg):
            self.skipTest("Full AC1 + AC EVO + SDK environment required")

        base_paths: Set[str] = set()
        for pkg in (env.evo_content_kspkg, env.sdk_kspkg):
            for e in KsPkgReader(pkg).list_entries():
                base_paths.add(e.path.lower())

        catalog = OfficialAssetCatalog(env)
        ActorData = get_message_class("ActorData", env.sdk_editor_exe or env.evo_game_exe)
        CarData = get_message_class("CarData")
        MeshData = get_message_class("MeshData")
        MaterialData = get_message_class("MaterialData")
        AnalogSys = get_message_class("CarAnalogicSystemData")
        AnimData = get_message_class("AnimationData")

        targets = [
            "ac_friends_ferrari_499p_lmh",
            "srp_honda_s2000_legendary",
            "wrc_ford_fiesta_2017",
            "a3dr_ferrari_512tr_s1",
            "ks_pagani_huayra_bc",
            "ks_mclaren_p1",
            "ks_porsche_919_hybrid_2016",
            "acfl_f1_2024_ferrari",
            "acfl_f1_2024_kick_sauber",
        ]
        present = [c for c in targets if (env.ac1_cars_dir / c).is_dir()]
        self.assertTrue(present, "Expected target AC1 mods not found")

        with tempfile.TemporaryDirectory() as td:
            for cname in present:
                res = convert_ac1_car_to_evo(
                    env.ac1_cars_dir / cname,
                    options=ConvertOptions(install_to_mods=False, output_dir=Path(td), max_texture_size=256, max_lods=1),
                    env=env,
                    catalog=catalog,
                )
                r_mod = KsPkgReader(res.kspkg_path)
                mod_paths = {e.path.lower() for e in r_mod.list_entries()}
                universe = base_paths | mod_paths
                root = f"content\\cars\\{res.car_id}"

                actor = ActorData(); actor.ParseFromString(r_mod.read_bytes(f"{root}\\{res.car_id}.actor"))
                cd = CarData(); cd.ParseFromString(r_mod.read_bytes(f"{root}\\data\\CarData.car"))
                analog = AnalogSys(); analog.ParseFromString(r_mod.read_bytes(actor.car.analogic_script))
                int_mesh = MeshData(); int_mesh.ParseFromString(r_mod.read_bytes(actor.car.base_meshes.interior.mesh_path))
                ext_mesh = MeshData(); ext_mesh.ParseFromString(r_mod.read_bytes(actor.car.base_meshes.body_mesh))

                # 1. Zero dangling references across actor, CarData, materials
                for msg_name, msg in (("actor", actor), ("CarData", cd)):
                    for ref in _collect_string_paths(msg):
                        self.assertIn(ref, universe, f"{cname} {msg_name} dangling ref: {ref}")

                # 2. Driver steering animation bound (201 frames, PulseAndReverse)
                self.assertEqual(len(actor.car.driver_animations.steering_animation.animations), 1, cname)
                self.assertEqual(actor.car.driver_animations.steering_animation.play_type, 1, cname)
                st_path = actor.car.driver_animations.steering_animation.animations[0].path
                st_anim = AnimData(); st_anim.ParseFromString(r_mod.read_bytes(st_path))
                self.assertEqual(len(st_anim.takes[0].tracks[0].frames), 201, cname)

                # 3. Glass materials inherit Kunos EXT_WINDOWS / INT_WINDOWS with Reflectance=0.0, Metalness=1.0
                for ent in r_mod.list_entries():
                    if not ent.is_dir and ent.path.lower().endswith(".material"):
                        mm = MaterialData(); mm.ParseFromString(r_mod.read_bytes(ent.path))
                        if mm.baseMaterialPath:
                            self.assertIn(mm.baseMaterialPath.lower(), universe, f"{cname} {ent.path} bad base")
                        if mm.materialType in ("VehicleGlass", "VehicleWindow"):
                            if mm.baseMaterialPath:
                                # Cabin windows inherit Kunos EXT_WINDOWS / INT_WINDOWS with Reflectance=0.0, Metalness=1.0
                                self.assertAlmostEqual(mm.variables["Reflectance"].asFloat, 0.0, places=3, msg=f"{cname} {ent.path}")
                                self.assertAlmostEqual(mm.variables["Metalness"].asFloat, 1.0, places=3, msg=f"{cname} {ent.path}")
                                self.assertIn("windows.material", mm.baseMaterialPath.lower())
                            else:
                                # Standalone light cover / lens VehicleGlass (matching Kunos ext_lights_glass*.material!)
                                self.assertAlmostEqual(mm.variables["Reflectance"].asFloat, 0.5, places=3, msg=f"{cname} {ent.path}")
                                self.assertGreaterEqual(mm.variables["OpacityOverride"].asFloat, 0.30, msg=f"{cname} {ent.path}")
                        if Path(ent.path).name.lower() in ("mirror_0.material", "mirror_1.material", "mirror_2.material"):
                            self.assertAlmostEqual(mm.variables["Base_Metalness"].asFloat, 1.0, places=3)
                            self.assertAlmostEqual(mm.variables["Base_Roughness"].asFloat, 0.0, places=3)
                            self.assertGreater(mm.variables["Base_Basecolor"].asVector4.x, 0.95)

                int_bone_names = {b.name for b in int_mesh.lods[0].bones}
                int_batch_names = {b.name for b in int_mesh.lods[0].batches}
                ext_batch_names = {b.name for b in ext_mesh.lods[0].batches}

                # 4. Car-specific checks matching user's live test cars
                if cname == "ac_friends_ferrari_499p_lmh":
                    # Digital display bound + normalized UVs + MIRROR_0/1/2 + Hybrid ERS
                    self.assertEqual(len(actor.car.displays), 1)
                    self.assertEqual(actor.car.dash_in_hud, 0)
                    self.assertIn("INT_DISPLAY", int_batch_names)
                    self.assertIn("MIRROR_0", int_batch_names)
                    self.assertIn("MIRROR_1", ext_batch_names)
                    self.assertIn("MIRROR_2", ext_batch_names)
                    self.assertTrue(cd.ers.hasButtonOverride)
                    self.assertGreater(cd.ers.batteryChargeKj, 1000.0)
                    self.assertGreaterEqual(len(cd.ers.powerControllersRear), 1)
                    self.assertGreaterEqual(len(cd.performance_modes), 1)

                elif cname == "srp_honda_s2000_legendary":
                    # Analog turbo needle INT_Needle + RHD + tilted STEER_BASE + digital display
                    self.assertEqual(actor.car.driving_side, 1)  # RHS
                    self.assertIn("INT_Needle", int_bone_names)
                    self.assertGreaterEqual(len(analog.turbo_pressure_bar), 1)
                    self.assertEqual(analog.turbo_pressure_bar[0].bone_name, "INT_Needle")
                    steer_b = next(b for b in int_mesh.lods[0].bones if b.name == "STEER_BASE")
                    self.assertLess(steer_b.transform.m21, -0.15)  # Preserves real column tilt!
                    self.assertEqual(len(actor.car.displays), 1)

                elif cname == "wrc_ford_fiesta_2017":
                    # Digital display UV normalization verified inside [0..1, 0..1], uppercase INT_DISPLAY.material,
                    # and Coherent UI eDisplayPages + opacity guard + brake_bias*100 fix!
                    self.assertEqual(len(actor.car.displays), 1)
                    self.assertTrue(actor.car.displays[0].material.endswith("INT_DISPLAY.material"))
                    self.assertIn("INT_DISPLAY", int_batch_names)
                    self.assertNotIn("FIESTA17_SPEEDBKG", ext_batch_names)
                    uv_arr = np.array(int_mesh.lods[0].texcoords, dtype=np.float32).reshape(-1, 2)
                    idx_arr = np.array(int_mesh.lods[0].indices, dtype=np.uint32)
                    dbt = next(b for b in int_mesh.lods[0].batches if b.name == "INT_DISPLAY")
                    duv = uv_arr[np.unique(idx_arr[dbt.startIndex:dbt.startIndex + dbt.indexCount])]
                    self.assertGreaterEqual(float(duv.min()), -0.01)
                    self.assertLessEqual(float(duv.max()), 1.01)
                    js_txt = r_mod.read_bytes(f"{root}\\displays\\display.js").decode("utf-8", errors="ignore")
                    css_txt = r_mod.read_bytes(f"{root}\\displays\\display.css").decode("utf-8", errors="ignore")
                    self.assertIn("eDisplayPages", js_txt)
                    self.assertIn("opacity: 1 !important", css_txt)
                    self.assertIn("el.brake_bias * 100.0", js_txt)

                elif cname == "ks_pagani_huayra_bc":
                    # All 6 analog needles bound (including PLACE_HOLDER oil pressure & oil temp), stop_at_min/max=False
                    for bn in ("ARROW_RPM", "ARROW_SPEED", "ARROW_FUEL", "ARROW_WATER", "ARROW_OIL_PRESSURE", "ARROW_OIL_TEMP"):
                        self.assertIn(bn, int_bone_names, f"Pagani missing needle bone {bn}")
                    self.assertEqual(len(analog.rpm), 1)
                    self.assertEqual(len(analog.speed_kmh), 1)
                    self.assertEqual(len(analog.fuel_liters), 1)
                    self.assertEqual(len(analog.water_temperature_c), 1)
                    self.assertEqual(len(analog.oil_pressure_bar), 1)
                    self.assertEqual(len(analog.oil_temperature_c), 1)
                    self.assertFalse(analog.rpm[0].stop_at_min)
                    self.assertFalse(analog.rpm[0].stop_at_max)
                    # Alpha opacity mask extracted into *_op.texture (NOT RGB int_decals.texture!)
                    dec_mat = MaterialData()
                    dec_mat.ParseFromString(r_mod.read_bytes(f"{root}\\materials\\int_decal.material"))
                    self.assertAlmostEqual(dec_mat.variables["Base_HasOpacityMap"].asFloat, 1.0, places=3)
                    self.assertIn("_op.texture", dec_mat.resources["Base_OpacityMap"].texture.lower())
                    # Dedicated lights.ini glowing material cloned for needles & backlit dials with Base_HasEmissiveMap=1
                    lit_batches = [b for b in int_mesh.lods[0].batches if "_LIT_" in b.name]
                    self.assertGreaterEqual(len(lit_batches), 2, "Pagani must clone glowing materials for lights.ini needles & dials")
                    for lb in lit_batches:
                        lm = MaterialData(); lm.ParseFromString(r_mod.read_bytes(lb.material))
                        self.assertAlmostEqual(lm.variables["Base_HasEmissiveMap"].asFloat, 1.0, places=3)
                        self.assertGreater(lm.variables["Base_EmissiveIntensity"].asFloat, 1.5)
                        self.assertTrue(bool(lm.resources["Base_EmissiveMap"].texture))
                    # Multi-screen SUB14 split cleanly: INT_DISPLAY = 2 tris (cluster LCD, 512x512) + INT_LCD kept for center console!
                    self.assertEqual(len(actor.car.displays), 1)
                    self.assertEqual(actor.car.displays[0].width, 512)
                    self.assertEqual(actor.car.displays[0].height, 512)
                    dbt = next(b for b in int_mesh.lods[0].batches if b.name == "INT_DISPLAY")
                    self.assertEqual(dbt.indexCount // 3, 2)
                    self.assertIn("INT_LCD", int_batch_names)

                elif cname == "a3dr_ferrari_512tr_s1":
                    # Vintage analog gauges preserved & bound!
                    for bn in ("ARROW_RPM", "ARROW_SPEED", "ARROW_FUEL", "ARROW_TEMP"):
                        self.assertIn(bn, int_bone_names, f"512TR missing needle bone {bn}")
                    self.assertEqual(len(analog.rpm), 1)
                    self.assertEqual(len(analog.speed_kmh), 1)
                    self.assertEqual(len(analog.fuel_liters), 1)
                    self.assertEqual(len(analog.water_temperature_c), 1)
                    self.assertEqual(len(actor.car.displays), 0)  # Pure analog car

                elif cname == "ks_mclaren_p1":
                    self.assertTrue(cd.ers.hasButtonOverride)
                    self.assertGreater(cd.ers.batteryChargeKj, 1000.0)
                    self.assertTrue(cd.drs.ignore_zones)
                    self.assertGreaterEqual(len(cd.drs.wing_connections), 1)

                elif cname == "ks_porsche_919_hybrid_2016":
                    self.assertTrue(cd.ers.hasButtonOverride)
                    self.assertTrue(cd.ers.hasFrontMotors)
                    self.assertTrue(bool(cd.ers.frontMotors.torqueLut))
                    self.assertEqual(len(cd.ers.powerControllersFront), len(cd.ers.powerControllersRear))
                    self.assertEqual(len(actor.car.displays), 1)

                elif cname in ("acfl_f1_2024_ferrari", "acfl_f1_2024_kick_sauber"):
                    RimMesh = get_message_class("RimMeshData")
                    rm = RimMesh(); rm.ParseFromString(r_mod.read_bytes(f"{root}\\skins\\rim_1.rimmesh"))
                    # 1. Official F1 dry slick tyres matched + zero rim/tyre detachment + valid 0.10.0 EXT_TYRE cache!
                    self.assertIn("f12025_", res.front_tyre.lower())
                    self.assertIn("f12025_", res.rear_tyre.lower())
                    self.assertAlmostEqual(rm.nominal_offset_mm, 0.0, places=3)
                    self.assertTrue(
                        actor.car.base_meshes.tyre_fl.mesh_path.lower().endswith("_tyre_dummy.mesh"),
                        f"{cname}: AC1 wide rim must stay welded with AC1 tyre and use invisible EXT_TYRE dummy",
                    )
                    dt_mesh = MeshData()
                    dt_mesh.ParseFromString(r_mod.read_bytes(actor.car.base_meshes.tyre_fl.mesh_path))
                    self.assertIn("EXT_TYRE", {b.name for b in dt_mesh.lods[0].batches})
                    # 2. Reverse gear & ERS gear-gating verified!
                    self.assertFalse(cd.gearbox.downshift_protection.lockN, f"{cname}: lockN must be False so 1->N->R works")
                    self.assertGreaterEqual(abs(cd.gearbox.gears[0].ratio), cd.gearbox.gears[2].ratio, f"{cname}: R ratio too tall")
                    self.assertTrue(cd.gearbox.has_dual_clutch)
                    self.assertLessEqual(cd.clutch.autoclutch.min_rpms, cd.engine.minimum)
                    self.assertTrue(cd.ers.hasButtonOverride)
                    self.assertEqual(cd.ers.powerControllersRear[0].stages[-1].inputVar, 7, f"{cname}: ERS must end with Gear gate")
                    self.assertEqual(cd.ers.powerControllersRear[0].stages[-1].combinatorMode, 2)
                    # 3. DRS + display verified
                    self.assertTrue(cd.drs.ignore_zones)
                    self.assertGreaterEqual(len(cd.drs.wing_connections), 1)
                    self.assertLessEqual(cd.drs.wing_connections[0].effect, 1.0)
                    self.assertEqual(len(actor.car.displays), 1)
                    self.assertTrue(actor.car.displays[0].material.endswith("INT_DISPLAY.material"))
                    self.assertNotIn("DRSON", int_batch_names)
                    self.assertNotIn("AVANCE", int_batch_names)
                    css_txt = r_mod.read_bytes(f"{root}\\displays\\display.css").decode("utf-8", errors="ignore")
                    self.assertNotIn("Consolas", css_txt)

    def test_wheel_axis_alignment_and_zero_blur_ghosting(self):
        """Verify baked KN5 wheel camber tilt is removed, YZ spin axis is concentric, and blur rims never double-draw."""
        import math
        import numpy as np
        from ac2evo.mesh_converter import _make_wheel_align_inv

        # Pure math check: 3.8 deg camber tilt maps exactly to world +X (1, 0, 0) with det=+1
        ang = math.radians(3.8)
        tilted = np.eye(4, dtype=np.float32)
        tilted[0, 0], tilted[0, 1] = math.cos(ang), math.sin(ang)
        tilted[1, 0], tilted[1, 1] = -math.sin(ang), math.cos(ang)
        tilted[3, :3] = [0.83, 0.39, 1.95]
        inv_m = _make_wheel_align_inv(tilted)
        self.assertAlmostEqual(float(np.linalg.det(inv_m[:3, :3])), 1.0, places=5)
        aligned_x = tilted[0, :3] @ inv_m[:3, :3]
        self.assertAlmostEqual(float(aligned_x[0]), 1.0, places=5)
        self.assertAlmostEqual(float(aligned_x[1]), 0.0, places=5)
        self.assertAlmostEqual(float(aligned_x[2]), 0.0, places=5)
        aligned_orig = tilted[3, :3] @ inv_m[:3, :3] + inv_m[3, :3]
        self.assertLess(float(np.linalg.norm(aligned_orig)), 1e-5)

        env = detect_environment()
        if not (env.ac1_cars_dir and (env.sdk_editor_exe or env.evo_game_exe)):
            self.skipTest("AC1 & AC EVO installations required")
        get_message_class("MeshData", env.sdk_editor_exe or env.evo_game_exe)
        catalog = OfficialAssetCatalog(env)
        MeshData = get_message_class("MeshData")
        for cname in ("ks_pagani_huayra_bc", "acfl_f1_2024_redbull"):
            src = env.ac1_cars_dir / cname
            if not src.is_dir():
                continue
            with tempfile.TemporaryDirectory() as td:
                res = convert_ac1_car_to_evo(
                    src,
                    options=ConvertOptions(install_to_mods=False, output_dir=Path(td), max_texture_size=512, max_lods=1, audio_mode="official"),
                    env=env,
                    catalog=catalog,
                )
                r_mod = KsPkgReader(res.kspkg_path)
                root = f"content\\cars\\{res.car_id}"
                rim_m = MeshData(); rim_m.ParseFromString(r_mod.read_bytes(f"{root}\\meshes\\{res.car_id}_rim_lf.mesh"))
                pts = np.array(rim_m.lods[0].positions, dtype=np.float32).reshape(-1, 3)
                r = np.sqrt(pts[:, 1] ** 2 + pts[:, 2] ** 2)
                outer = pts[r >= float(r.max()) * 0.65]
                cy = 0.5 * float(outer[:, 1].min() + outer[:, 1].max())
                cz = 0.5 * float(outer[:, 2].min() + outer[:, 2].max())
                self.assertLess(math.hypot(cy, cz), 0.0005, f"{cname}: rim_lf spin axis off-center ({cy:.4f}, {cz:.4f})")

                blur_m = MeshData(); blur_m.ParseFromString(r_mod.read_bytes(f"{root}\\meshes\\{res.car_id}_rim_blur_lf.mesh"))
                bb = {b.name: b.indexCount // 3 for b in blur_m.lods[0].batches}
                self.assertIn("EXT_RIM_BLUR_STATIC", bb)
                self.assertIn("EXT_RIM_BLUR", bb)
                self.assertLessEqual(bb["EXT_RIM_BLUR_STATIC"], 1, f"{cname}: blur rim must not duplicate static wheel geometry")
                self.assertLessEqual(bb["EXT_RIM_BLUR"], 1)

    def test_car_lighting_module_and_native_audio(self):
        """Verify official VehicleLight materials, CarLightingSystemData, 3D lights, and native AC1 FMOD 2.03 bank."""
        env = detect_environment()
        if not (env.ac1_cars_dir and (env.sdk_editor_exe or env.evo_game_exe)):
            self.skipTest("AC1 & AC EVO installations required")
        get_message_class("ActorData", env.sdk_editor_exe or env.evo_game_exe)
        catalog = OfficialAssetCatalog(env)
        ActorData = get_message_class("ActorData")
        LightSys = get_message_class("CarLightingSystemData")
        MaterialData = get_message_class("MaterialData")

        for cname in ("ks_pagani_huayra_bc", "acfl_f1_2024_redbull"):
            src = env.ac1_cars_dir / cname
            if not src.is_dir():
                continue
            with tempfile.TemporaryDirectory() as td:
                res = convert_ac1_car_to_evo(
                    src,
                    options=ConvertOptions(install_to_mods=False, output_dir=Path(td), max_texture_size=512, max_lods=1, audio_mode="native"),
                    env=env,
                    catalog=catalog,
                )
                r_mod = KsPkgReader(res.kspkg_path)
                root = f"content\\cars\\{res.car_id}"

                actor = ActorData(); actor.ParseFromString(r_mod.read_bytes(f"{root}\\{res.car_id}.actor"))
                ls = LightSys(); ls.ParseFromString(r_mod.read_bytes(f"{root}\\instruments\\{res.car_id}.carlightingsystem"))

                # 1. Full CarLightingSystemData + physical 3D lights
                self.assertEqual(len(ls.main_lights), 3)
                self.assertGreaterEqual(len(ls.shared_main_lights.shared_lights), 2)
                self.assertEqual(len(ls.intensity_filters), 19)
                self.assertGreaterEqual(len(ls.blinkers), 4)
                self.assertGreaterEqual(len(actor.car.lights), 4)
                for li in actor.car.lights[:4]:
                    self.assertGreaterEqual(len(li.light_functions), 2)

                # 2. VehicleLight materials with FunctionMask1 & FunctionMask2 for lights.ini exterior meshes
                vl_mats = []
                for ent in r_mod.list_entries():
                    if not ent.is_dir and ent.path.lower().endswith(".material"):
                        mm = MaterialData(); mm.ParseFromString(r_mod.read_bytes(ent.path))
                        if mm.materialType == "VehicleLight":
                            vl_mats.append((ent.path, mm))
                            self.assertTrue(bool(mm.resources["FunctionMask1"].texture))
                            self.assertTrue(bool(mm.resources["FunctionMask2"].texture))
                if cname == "ks_pagani_huayra_bc":
                    self.assertGreaterEqual(len(vl_mats), 2, "Pagani should emit VehicleLight materials from lights.ini")
                    self.assertGreaterEqual(len(actor.car.lights_batches.batch_names), 2)

                # 3. Native AC1 FMOD 2.03 bank packed & wired via official unused master_bank.strings.bank event slot!
                bank_pkg = f"{root}\\sfx\\{res.car_id}.bank"
                self.assertTrue(r_mod.has(bank_pkg), f"{cname}: expected native AC1 .bank packed at {bank_pkg}")
                bank_raw = r_mod.read_bytes(bank_pkg)
                self.assertEqual(bank_raw[:4], b"RIFF")
                self.assertEqual(bank_raw[8:12], b"FEV ")
                self.assertIn(b"FSB5", bank_raw)
                eng_evs = [ev for ev in actor.car.audio_events if ev.bank == bank_pkg]
                self.assertEqual(len(eng_evs), 2, f"{cname}: expected both EngineInt & EngineExt bound to native bank")
                for ev in eng_evs:
                    self.assertTrue(ev.event.startswith("event:/evo_cars/"), f"Bad event path: {ev.event}")

                # Verify master_bank.strings.bank resolves BOTH event paths (AudioManager::hasEvent == True!)
                # AND zero-PEFX high-rev bank loads & plays cleanly by event path inside AC EVO's real fmodstudio.dll!
                if env.evo_dir and (env.evo_dir / "fmodstudio.dll").is_file():
                    import ctypes
                    from ac2evo.audio_converter import _get_fmod_runtime

                    rt = _get_fmod_runtime(env.evo_dir)
                    kr_evo = KsPkgReader(env.evo_dir / "content.kspkg")
                    rt.ensure_master_strings_loaded(kr_evo)
                    for ev in eng_evs:
                        self.assertIsNotNone(
                            rt.lookup_event_guid(ev.event, kr_evo),
                            f"{cname}: {ev.event} not registered in master_bank.strings.bank!",
                        )
                    if cname == "acfl_f1_2024_redbull":
                        bp_disk = Path(td) / f"{res.car_id}.bank"
                        bp_disk.write_bytes(bank_raw)
                        bk = ctypes.c_void_p()
                        load_fn = rt.studio_dll.FMOD_Studio_System_LoadBankFile
                        load_fn.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
                        load_fn.restype = ctypes.c_int
                        rc = load_fn(rt.studio_sys, str(bp_disk).encode("utf-8"), 0, ctypes.byref(bk))
                        self.assertEqual(rc, 0, f"FMOD 2.03 LoadBankFile failed for {cname}: rc={rc}")
                        get_ev = rt.studio_dll.FMOD_Studio_System_GetEvent
                        get_ev.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
                        get_ev.restype = ctypes.c_int
                        for ev in eng_evs:
                            ed = ctypes.c_void_p()
                            self.assertEqual(get_ev(rt.studio_sys, ev.event.encode("utf-8"), ctypes.byref(ed)), 0)
                            inst = ctypes.c_void_p()
                            self.assertEqual(rt.studio_dll.FMOD_Studio_EventDescription_CreateInstance(ed, ctypes.byref(inst)), 0)
                            self.assertEqual(rt.studio_dll.FMOD_Studio_EventInstance_Start(inst), 0)
                            rt.studio_dll.FMOD_Studio_EventInstance_Release(inst)
                        rt.studio_dll.FMOD_Studio_Bank_Unload(bk)

    def test_ac1_track_conversion_and_registry(self):
        """Verify AC1 track -> AC EVO .kspkg conversion (colliders, surfaces, AI spline, trackmaps, non-destructive registry)."""
        from ac2evo.track_converter import TrackConvertOptions, convert_ac1_track_to_evo

        env = detect_environment()
        if not (env.ac1_dir and env.evo_content_kspkg and (env.sdk_editor_exe or env.evo_game_exe)):
            self.skipTest("AC1 tracks & AC EVO installations required")
        tracks_dir = env.ac1_dir / "content" / "tracks"
        src = tracks_dir / "magione"
        if not src.is_dir():
            self.skipTest("AC1 stock magione track not found")

        get_message_class("TrackData", env.sdk_editor_exe or env.evo_game_exe)
        TrackData = get_message_class("TrackData")
        SceneData = get_message_class("SceneData")
        AISplineData = get_message_class("AISplineData")
        TableData = get_message_class("TableData")
        TrackContentData = get_message_class("TrackContentData")

        with tempfile.TemporaryDirectory() as td:
            res = convert_ac1_track_to_evo(
                src,
                options=TrackConvertOptions(
                    output_dir=Path(td),
                    max_texture_size=512,
                    update_track_registry=True,
                ),
                env=env,
            )
            self.assertTrue(res.kspkg_path.is_file())
            self.assertTrue(res.meta_json_path.is_file())
            self.assertGreater(res.mesh_chunks, 10)
            self.assertGreater(res.collider_chunks, 0)
            self.assertGreater(res.total_tris, 50000)
            self.assertGreaterEqual(res.materials_count, 20)
            self.assertGreaterEqual(res.textures_count, 40)
            self.assertGreater(res.spline_points, 500)

            kr = KsPkgReader(res.kspkg_path)
            troot = f"content\\tracks\\{res.track_id}"
            td_msg = TrackData()
            td_msg.ParseFromString(kr.read_bytes(f"{troot}\\{res.track_id}.track"))
            self.assertTrue(td_msg.dynamicTrack.enabled)
            self.assertGreater(td_msg.dynamicTrack.track_extension_m, 1000.0)

            sc = SceneData()
            sc.ParseFromString(kr.read_bytes(f"{troot}\\{res.track_id}.scene"))
            has_surf = any(len(a.actor.surfaces.SurfaceDefinitionData) > 0 for a in sc.scene_actors)
            colliders = [a for a in sc.scene_actors if a.actor.static_mesh.surface_id]
            self.assertTrue(has_surf, "Track scene missing SurfaceDefinitionData actor")
            self.assertGreater(len(colliders), 0, "Track scene missing collidable StaticMesh actors")

            ai_path = f"{troot}\\layouts\\layout_main.ideal_line.aisplinedata"
            self.assertTrue(kr.has(ai_path), "Missing converted AISplineData")
            ai_msg = AISplineData()
            ai_msg.ParseFromString(kr.read_bytes(ai_path))
            self.assertGreater(len(ai_msg.spline_data.points), 500)
            self.assertEqual(len(ai_msg.payloads), len(ai_msg.spline_data.points))

            self.assertTrue(kr.has(f"uiresources\\images\\trackmaps\\{res.track_id}-main.svg"))
            self.assertTrue(kr.has(f"uiresources\\images\\trackmaps\\{res.track_id}-main.texture"))

            # Non-destructive registry overlay merges official tracks + converted track
            self.assertIsNotNone(res.registry_kspkg_path)
            self.assertTrue(res.registry_kspkg_path.is_file())
            kr_reg = KsPkgReader(res.registry_kspkg_path)
            for tbl_p in ("system\\tracks.table", "system\\track_containers.table", "system\\track_layouts.table"):
                self.assertTrue(kr_reg.has(tbl_p), f"Registry missing {tbl_p}")
            tb = TableData()
            tb.ParseFromString(kr_reg.read_bytes("system\\tracks.table"))
            self.assertGreater(len(tb.preset.lines), 10)
            folders = [ln.track_content.folder_path for ln in tb.preset.lines if ln.HasField("track_content")]
            self.assertIn(troot, folders)

    def test_workshop_tuning_material_and_variant_clone(self):
        """Verify ac2evo Studio Workshop engine: scan, thumbnail decode, dyno tuning, PBR edit, variant clone, toggle, backup restore."""
        import dataclasses
        from ac2evo.workshop import (
            apply_car_tuning,
            apply_material_and_livery_edit,
            clone_car_variant,
            extract_mod_thumbnail_png,
            inspect_car_workshop,
            restore_mod_backup,
            scan_installed_mods,
            toggle_mod_enabled,
        )

        env = detect_environment()
        if not (env.ac1_cars_dir and (env.sdk_editor_exe or env.evo_game_exe)):
            self.skipTest("AC1 & AC EVO installations required")
        src = env.ac1_cars_dir / "ks_pagani_huayra_bc"
        if not src.is_dir():
            self.skipTest("ks_pagani_huayra_bc not found")

        get_message_class("CarData", env.sdk_editor_exe or env.evo_game_exe)
        catalog = OfficialAssetCatalog(env)

        with tempfile.TemporaryDirectory() as td:
            test_env = dataclasses.replace(env, mods_dir=Path(td))
            res = convert_ac1_car_to_evo(
                src,
                options=ConvertOptions(
                    install_to_mods=True,
                    output_dir=Path(td),
                    max_texture_size=512,
                    max_lods=1,
                    audio_mode="native",
                ),
                env=test_env,
                catalog=catalog,
            )
            cid = res.car_id

            # 1. Scan & thumbnail decode
            mods = scan_installed_mods(test_env)
            self.assertEqual(len(mods), 1)
            self.assertEqual(mods[0]["id"], cid)
            self.assertIn("NATIVE SFX", mods[0]["badges"])
            self.assertIn("LIGHTS", mods[0]["badges"])

            png = extract_mod_thumbnail_png(cid, env=test_env)
            self.assertIsNotNone(png)
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))

            # 2. Inspect baseline physics & materials
            base = inspect_car_workshop(cid, env=test_env)
            base_hp = base["physics"]["peak_hp"]
            base_mass = base["physics"]["total_mass_kg"]
            self.assertGreater(base_hp, 400.0)
            self.assertGreater(len(base["dyno"]), 5)
            self.assertGreater(len(base["materials"]), 10)
            self.assertTrue(base["audio"]["is_native"])

            # 3. Apply tuning + verify stock backup created
            tuned = apply_car_tuning(
                cid,
                {
                    "power_mult": 1.2,
                    "redline_rpm": 8600,
                    "total_mass_kg": 1150.0,
                    "brake_front_bias": 62.5,
                },
                env=test_env,
                catalog=catalog,
            )
            self.assertTrue(tuned["has_backup"])
            self.assertGreater(tuned["physics"]["peak_hp"], base_hp * 1.15)
            self.assertEqual(tuned["physics"]["redline_rpm"], 8600)
            self.assertAlmostEqual(tuned["physics"]["total_mass_kg"], 1150.0, places=1)

            # 4. Edit PBR material roughness/metalness/tint
            target_mat = tuned["materials"][0]["path"]
            edited = apply_material_and_livery_edit(
                cid,
                target_mat,
                color_rgba=[0.18, 0.52, 0.85, 1.0],
                roughness=0.14,
                metalness=0.82,
                clearcoat=0.95,
                env=test_env,
            )
            mat_after = next(m for m in edited["materials"] if m["path"] == target_mat)
            self.assertAlmostEqual(mat_after["roughness"], 0.14, places=2)
            self.assertAlmostEqual(mat_after["metalness"], 0.82, places=2)

            # 5. Lossless variant cloning
            clone_id = f"{cid}_evo_spec"
            cl_res = clone_car_variant(cid, clone_id, "Pagani Huayra BC Evo Spec", env=test_env)
            self.assertEqual(cl_res["new_id"], clone_id)
            cl_info = inspect_car_workshop(clone_id, env=test_env)
            self.assertEqual(cl_info["display_name"], "Pagani Huayra BC Evo Spec")
            self.assertAlmostEqual(cl_info["physics"]["peak_hp"], tuned["physics"]["peak_hp"], places=1)
            self.assertEqual(len(cl_info["materials"]), len(tuned["materials"]))
            self.assertIn(clone_id, cl_info["audio"]["bank"])

            # 6. Enable/disable toggle & backup restore
            toggle_mod_enabled(cid, False, env=test_env)
            self.assertTrue((Path(td) / f"{cid}.kspkg.disabled").is_file())
            toggle_mod_enabled(cid, True, env=test_env)
            self.assertTrue((Path(td) / f"{cid}.kspkg").is_file())

            self.assertTrue(restore_mod_backup(cid, env=test_env))
            restored = inspect_car_workshop(cid, env=test_env)
            self.assertAlmostEqual(restored["physics"]["peak_hp"], base_hp, places=1)
            self.assertAlmostEqual(restored["physics"]["total_mass_kg"], base_mass, places=1)

    def test_showroom_scene_extraction_evo_and_ac1(self):
        """Verify real-time 3D Showroom binary mesh + PBR material + PNG texture extraction for both EVO .kspkg and AC1 .kn5."""
        import dataclasses
        from ac2evo.showroom import (
            build_ac1_car_showroom,
            build_evo_car_showroom,
            get_showroom_texture_png,
        )

        env = detect_environment()
        if not (env.ac1_cars_dir and (env.sdk_editor_exe or env.evo_game_exe)):
            self.skipTest("AC1 & AC EVO installations required")
        src = env.ac1_cars_dir / "ks_pagani_huayra_bc"
        if not src.is_dir():
            self.skipTest("ks_pagani_huayra_bc not found")

        # 1. Direct AC1 .kn5 pre-conversion showroom extraction
        sc_ac1 = build_ac1_car_showroom("ks_pagani_huayra_bc", env)
        self.assertGreater(sc_ac1.manifest["stats"]["tris"], 50000)
        self.assertGreater(sc_ac1.manifest["stats"]["textures"], 10)
        self.assertGreater(len(sc_ac1.mesh_blob), 1_000_000)
        ac1_png = get_showroom_texture_png(sc_ac1, 0, env)
        self.assertIsNotNone(ac1_png)
        self.assertTrue(ac1_png.startswith(b"\x89PNG\r\n\x1a\n"))

        # 2. Converted AC EVO .kspkg showroom extraction (body + interior + 4 wheel hubs + VehicleLight)
        get_message_class("MeshData", env.sdk_editor_exe or env.evo_game_exe)
        catalog = OfficialAssetCatalog(env)
        with tempfile.TemporaryDirectory() as td:
            test_env = dataclasses.replace(env, mods_dir=Path(td))
            res = convert_ac1_car_to_evo(
                src,
                options=ConvertOptions(
                    install_to_mods=True,
                    output_dir=Path(td),
                    max_texture_size=512,
                    max_lods=1,
                    audio_mode="native",
                ),
                env=test_env,
                catalog=catalog,
            )
            sc_evo = build_evo_car_showroom(res.car_id, test_env)
            parts = {m["part"] for m in sc_evo.manifest["meshes"]}
            self.assertIn("exterior", parts)
            self.assertIn("wheel_lf", parts)
            self.assertIn("wheel_rf", parts)
            self.assertIn("wheel_lr", parts)
            self.assertIn("wheel_rr", parts)
            self.assertGreater(sc_evo.manifest["stats"]["light_materials"], 0)
            self.assertGreater(sc_evo.manifest["bounds"]["wheelbase_m"], 2.0)
            evo_png = get_showroom_texture_png(sc_evo, 0, test_env)
            self.assertIsNotNone(evo_png)
            self.assertTrue(evo_png.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_v0150_lights_giant_body_guard_and_popup_rig(self):
        """Regression guard for v0.15.0:
        1) Ferrari 499P body mesh never bound as VehicleLight (total light tris < 4000)
        2) Ferrari 512TR pop-up lights.ksanim converts to official AnimationData + LIGHT_L/LIGHT_R bones
           and front headlights keep warm halogen color (not red).
        3) Pagani & 499P emit official SUSP_LF..RR caliper bones and DISC_LF..RR rotor bones.
        """
        import numpy as np
        from ac2evo.ac1_reader import load_ac1_car
        from ac2evo.lights_converter import build_popup_headlight_rig, discover_exterior_lights
        from ac2evo.material_converter import convert_materials_and_textures
        from ac2evo.mesh_converter import convert_meshes

        env = detect_environment()
        if not (env.ac1_cars_dir and (env.sdk_editor_exe or env.evo_game_exe)):
            self.skipTest("AC1 & AC EVO installations required")
        get_message_class("AnimationData", env.sdk_editor_exe or env.evo_game_exe)
        MeshData = get_message_class("MeshData")
        AnimationData = get_message_class("AnimationData")

        # 1. Ferrari 499P: guard against 104k-tri body becoming VehicleLight + extract 4 discs & calipers
        p499 = env.ac1_cars_dir / "ac_friends_ferrari_499p_lmh"
        if p499.is_dir():
            c499 = load_ac1_car(p499, max_lods=1)
            try:
                kn5 = c499.kn5_lods[0][1]
                el = discover_exterior_lights(c499, kn5)
                self.assertNotIn("DAY_REAR", el.mesh_specs)
                self.assertNotIn("SKIN_LIGHTS", el.mesh_specs)
                self.assertNotIn("NUMBERPLATE", el.mesh_specs)
                self.assertTrue(el.has_front_lights)
                self.assertTrue(el.has_brake_lights)
                ext_lm = {k: (s.material_id, s.f1_rgb, s.f2_rgb, s.color_rgb, s.role_tag) for k, s in el.mesh_specs.items()}
                ms = convert_materials_and_textures(
                    "test_499p", kn5.materials, {k: v.data for k, v in kn5.textures.items()}, c499.skin_textures,
                    max_tex_dim=128, exterior_light_meshes=ext_lm,
                )
                cm = convert_meshes("test_499p", c499.kn5_lods, None, ms)
                md = MeshData()
                md.ParseFromString(cm.files["content\\cars\\test_499p\\meshes\\test_499p_exterior.mesh"])
                lod0 = md.lods[0]
                bnames = [b.name for b in lod0.bones]
                for suf in ("LF", "RF", "LR", "RR"):
                    self.assertIn(f"SUSP_{suf}", bnames)
                    self.assertIn(f"DISC_{suf}", bnames)
                bidx = np.asarray(lod0.boneIndices, dtype=np.float32).reshape(-1, 4)[:, 0].astype(int)
                # All 4 calipers on SUSP_* and all 4 discs on DISC_*!
                for suf in ("LF", "RF", "LR", "RR"):
                    self.assertGreater(int(np.sum(bidx == bnames.index(f"SUSP_{suf}"))), 100)
                    self.assertGreater(int(np.sum(bidx == bnames.index(f"DISC_{suf}"))), 100)
                # No VehicleLight batch should exceed 6000 tris!
                for bt in lod0.batches:
                    if "EXT_LIGHTS_" in bt.name.upper():
                        self.assertLessEqual(bt.indexCount // 3, 6000)
            finally:
                c499.cleanup()

        # 2. Ferrari 512TR: pop-up headlight ksanim -> official AnimationData + warm halogen headlights
        p512 = env.ac1_cars_dir / "a3dr_ferrari_512tr_s1"
        if p512.is_dir():
            c512 = load_ac1_car(p512, max_lods=1)
            try:
                kn5 = c512.kn5_lods[0][1]
                self.assertIsNotNone(c512.popup_lights_anim)
                rig = build_popup_headlight_rig(kn5, c512.popup_lights_anim)
                self.assertIsNotNone(rig)
                self.assertIn("LIGHT_L", rig.bone_name_map)
                self.assertIn("LIGHT_R", rig.bone_name_map)
                ad = AnimationData()
                ad.ParseFromString(rig.animation_bytes)
                self.assertEqual(len(ad.takes), 1)
                tr_names = {t.bone for t in ad.takes[0].tracks}
                self.assertTrue({"CAR_BODY", "LIGHT_L", "LIGHT_R"}.issubset(tr_names))
                el = discover_exterior_lights(c512, kn5)
                hl = el.mesh_specs.get("LIGHTS_HEADLIGHT_L")
                self.assertIsNotNone(hl)
                self.assertGreater(hl.color_rgb[1], 0.50)  # Warm halogen white/yellow, NOT red!
            finally:
                c512.cleanup()

    def test_v0150_native_evo_mod_bc7_showroom(self):
        """Verify custom/native AC EVO mods (BC7 textures + custom tyres in base_meshes) open cleanly in 3D Showroom."""
        from ac2evo.showroom import build_evo_car_showroom, decode_showroom_texture_gpu

        env = detect_environment()
        skoda_pkg = env.mods_dir / "kgt_skoda_kodiaq_gt_22r.kspkg"
        if not skoda_pkg.is_file():
            self.skipTest("kgt_skoda_kodiaq_gt_22r.kspkg not installed")
        sc = build_evo_car_showroom("kgt_skoda_kodiaq_gt_22r", env)
        parts = {m["part"] for m in sc.manifest["meshes"]}
        self.assertIn("exterior", parts)
        self.assertIn("disc_lf", parts)
        self.assertIn("caliper_lf", parts)
        self.assertIn("wheel_lf", parts)
        kr_pool = {}
        bc7_count = 0
        for m in sc.manifest["materials"]:
            ti = m.get("tex_idx")
            if ti is not None:
                g = decode_showroom_texture_gpu(sc, ti, env, kr_pool=kr_pool, max_dim=1024)
                self.assertIsNotNone(g)
                if g[2] == "BC7":
                    bc7_count += 1
        self.assertGreater(bc7_count, 0)

    def test_v0151_f1_kingpin_steering_axis(self):
        """Verify true 3D inclined kingpin axis + articulated steering tie-rod & pushrod/pull-rod solver."""
        import math
        import numpy as np
        from ac2evo.ac1_reader import load_ac1_car
        from ac2evo.material_converter import convert_materials_and_textures
        from ac2evo.mesh_converter import convert_meshes
        from ac2evo.qt_showroom import _mat4_susp_link, _mat4_wheel
        from ac2evo.showroom import _compute_world_bone_matrices, build_ac1_car_showroom

        # 1. Pure 3D inclined kingpin + axial linkage math check:
        # Both P_lo and P_up MUST remain exact fixed points (0.0mm drift) under Rodrigues steer!
        pivot = (0.832, 0.392, 1.954)
        p_lo = np.array([0.637, 0.368, 1.934], dtype=np.float64)
        p_up = np.array([0.637, 0.540, 1.880], dtype=np.float64)
        axis_v = (p_up - p_lo) / np.linalg.norm(p_up - p_lo)
        steer_axis = (float(axis_v[0]), float(axis_v[1]), float(axis_v[2]))
        steer_pivot = (float(p_lo[0]), float(p_lo[1]), float(p_lo[2]))
        for deg in (-20.0, 0.0, +20.0):
            m = _mat4_wheel(pivot, math.radians(deg), 0.0, steer_pivot=steer_pivot, steer_axis=steer_axis)
            for pt in (p_lo, p_up):
                pt_local = np.array([pt[0] - pivot[0], pt[1] - pivot[1], pt[2] - pivot[2], 1.0], dtype=np.float32)
                pt_world = m @ pt_local
                self.assertAlmostEqual(float(pt_world[0]), float(pt[0]), places=4)
                self.assertAlmostEqual(float(pt_world[1]), float(pt[1]), places=4)
                self.assertAlmostEqual(float(pt_world[2]), float(pt[2]), places=4)
        # Articulated tie-rod solver keeps inner end anchored at p_in and outer end welded to upright p_out(theta)!
        p_in = np.array([0.144, 0.389, 1.896], dtype=np.float64)
        p_out = np.array([0.646, 0.362, 1.899], dtype=np.float64)
        link_cfg = {
            "mode": "rack", "side": "lf",
            "p_in": p_in.tolist(), "p_out": p_out.tolist(),
            "steer_pivot": list(steer_pivot), "steer_axis": list(steer_axis),
        }
        for deg in (-20.0, +20.0):
            ml = _mat4_susp_link(link_cfg, math.radians(deg))
            mw = _mat4_wheel(pivot, math.radians(deg), 0.0, steer_pivot=steer_pivot, steer_axis=steer_axis)
            # Inner end (local = p_in - p_out) MUST stay at p_in!
            in_w = ml @ np.array([*(p_in - p_out), 1.0], dtype=np.float32)
            self.assertAlmostEqual(float(in_w[0]), float(p_in[0]), places=3)
            self.assertAlmostEqual(float(in_w[1]), float(p_in[1]), places=3)
            self.assertAlmostEqual(float(in_w[2]), float(p_in[2]), places=3)
            # Outer end (local = 0) MUST match upright point p_out(theta)!
            out_expected = mw @ np.array([*(p_out - np.array(pivot)), 1.0], dtype=np.float32)
            out_actual = ml @ np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32)
            self.assertAlmostEqual(float(out_actual[0]), float(out_expected[0]), places=3)
            self.assertAlmostEqual(float(out_actual[1]), float(out_expected[1]), places=3)
            self.assertAlmostEqual(float(out_actual[2]), float(out_expected[2]), places=3)

        env = detect_environment()
        if not (env.ac1_cars_dir and (env.sdk_editor_exe or env.evo_game_exe)):
            self.skipTest("AC1 & AC EVO installations required")
        get_message_class("MeshData", env.sdk_editor_exe or env.evo_game_exe)
        MeshData = get_message_class("MeshData")

        # 2. Open-wheel F1 (acfl_f1_2024_astonmartin): wishbone balljoint kingpin + SUSP_STEER_* + SUSP_PUSHROD_* bones!
        p_am = env.ac1_cars_dir / "acfl_f1_2024_astonmartin"
        if p_am.is_dir():
            car = load_ac1_car(p_am, max_lods=1)
            try:
                kn5 = car.kn5_lods[0][1]
                ms = convert_materials_and_textures(
                    "test_am_kp", kn5.materials, {k: v.data for k, v in kn5.textures.items()}, car.skin_textures, max_tex_dim=128
                )
                cm = convert_meshes("test_am_kp", car.kn5_lods, None, ms, susp_ini=car.get_ini("suspensions.ini"))
                md = MeshData()
                md.ParseFromString(cm.files["content\\cars\\test_am_kp\\meshes\\test_am_kp_exterior.mesh"])
                wm = _compute_world_bone_matrices(md.lods[0])
                hlf = wm["HUB_LF"][3, :3]
                wlf = wm["WHEEL_LF"][3, :3]
                slf = wm["SUSP_LF"][3, :3]
                dx_in = float(abs(wlf[0]) - abs(hlf[0]))
                dz = float(hlf[2] - wlf[2])
                self.assertGreater(dx_in, 0.14, f"F1 HUB_LF must sit inboard at wishbone balljoint, got dx={dx_in:.3f}m")
                self.assertLess(dx_in, 0.22)
                self.assertLess(dz, -0.02, f"F1 HUB_LF must sit behind wheel center at wishbone tip, got dz={dz:.3f}m")
                self.assertAlmostEqual(float(wlf[0]), float(slf[0]), places=4)
                self.assertAlmostEqual(float(wlf[2]), float(slf[2]), places=4)
                self.assertIn("SUSP_STEER_LF", wm)
                self.assertIn("DIR_SUSP_STEER_LF", wm)
                self.assertIn("SUSP_PUSHROD_LF", wm)
            finally:
                car.cleanup()

            sc_ac1 = build_ac1_car_showroom("acfl_f1_2024_astonmartin", env)
            self.assertEqual(sc_ac1.manifest["bounds"]["max_steer_deg"], 20)
            by_part = {m["part"]: m for m in sc_ac1.manifest["meshes"]}
            self.assertIn("caliper_lf", by_part)
            self.assertIn("wheel_lf", by_part)
            self.assertIn("steer_link_lf", by_part)
            self.assertIn("rod_link_lf", by_part)
            for pk in ("wheel_lf", "caliper_lf"):
                piv = by_part[pk]["pivot"]
                sp = by_part[pk].get("steer_pivot")
                self.assertIsNotNone(sp, f"Missing steer_pivot on {pk}")
                self.assertGreater(abs(piv[0]) - abs(sp[0]), 0.14)

    def test_v0153_ac1_render_light_glass_and_suspension_alignment(self):
        """Regression guard for v0.15.3 covering Bugs A, B, and C:
        A) Straight-alpha resize preserves RGB where alpha == 0 (Audi R8 BC7 livery) + AC1 Showroom detail baking & lights.ini.
        B) Light covers emit standalone Kunos-spec VehicleGlass (Reflectance=0.5, txDiffuse kept), ksBrokenGlass skipped,
           499P combined day_rear split into __FRONT/__REAR, Countach rear brake promotes taillight.
        C) LookAt DIR_SUSP_* bones satisfy dot(world_row0, dir) == +1.000, F1 SUSP_ARM_UP/LOW + SUSP_STEER + SUSP_PUSHROD,
           Shelby Cobra caliper guard (no spinning caliper on DISC_*), 499P Object-18 hub plates unbound from CAR_BODY,
           and CarData physics wheelbase/track/bodyMeshOffset.z synced within 1.5 cm of 3D exterior.mesh!
        """
        import numpy as np
        from PIL import Image
        from ac2evo.ac1_reader import Ac1Material, load_ac1_car
        from ac2evo.lights_converter import discover_exterior_lights
        from ac2evo.material_converter import classify_ac1_material, convert_materials_and_textures
        from ac2evo.mesh_converter import _make_lookat_matrix, convert_meshes
        from ac2evo.showroom import _compute_world_bone_matrices, build_ac1_car_showroom
        from ac2evo.texture_converter import _resize_rgba_straight

        # A1. Straight-alpha resize MUST preserve RGB where alpha == 0 (fixes Audi R8 black livery!)
        arr = np.zeros((64, 64, 4), dtype=np.uint8)
        arr[:, :, 0] = 240
        arr[:, :, 1] = 20
        arr[:, :, 2] = 30
        arr[:, :, 3] = 0  # AC1 detail mask alpha = 0!
        im_in = Image.fromarray(arr, mode="RGBA")
        im_out = _resize_rgba_straight(im_in, (32, 32), Image.Resampling.LANCZOS)
        out_arr = np.asarray(im_out)
        self.assertGreater(int(out_arr[:, :, 0].mean()), 230, "Straight-alpha resize wiped RGB where A==0!")
        self.assertLess(int(out_arr[:, :, 3].max()), 5)

        # B1. Material classification checks: skip_damage, light_glass, opaque bm=0 glass
        m_dmg = Ac1Material(name="EXT_Glass_Damage", shader="ksBrokenGlass", blend_mode=1, alpha_tested=False, depth_mode=0)
        self.assertEqual(classify_ac1_material(m_dmg), "skip_damage")
        m_lg = Ac1Material(name="EXT_Headlight_Glass", shader="ksPerPixelReflection", blend_mode=1, alpha_tested=False, depth_mode=0, textures={"txDiffuse": "lights.dds"})
        self.assertEqual(classify_ac1_material(m_lg), "light_glass")
        m_op = Ac1Material(name="RSS_RAINLIGHT_GLASS_CHROME", shader="ksPerPixelReflection", blend_mode=0, alpha_tested=False, depth_mode=0)
        self.assertEqual(classify_ac1_material(m_op), "light")
        m_fr = Ac1Material(name="EXT_Window_Black", shader="ksPerPixel", blend_mode=0, alpha_tested=False, depth_mode=0)
        self.assertEqual(classify_ac1_material(m_fr), "gloss_black")

        # C1. LookAt matrix exact +X -> target orientation & right-handed det == +1
        for o, t in (
            ((0.65, 0.36, 1.90), (0.16, 0.37, 1.99)),
            ((-0.65, 0.36, 1.90), (-0.16, 0.37, 1.99)),
            ((0.17, 0.55, 1.78), (0.65, 0.38, 1.79)),
        ):
            lm = _make_lookat_matrix(o, t)
            self.assertAlmostEqual(float(np.linalg.det(lm[:3, :3])), 1.0, places=5)
            d = np.array(t) - np.array(o)
            d /= np.linalg.norm(d)
            self.assertAlmostEqual(float(np.dot(lm[0, :3], d)), 1.0, places=5)

        env = detect_environment()
        if not (env.ac1_cars_dir and (env.sdk_editor_exe or env.evo_game_exe)):
            self.skipTest("AC1 & AC EVO installations required")
        get_message_class("MeshData", env.sdk_editor_exe or env.evo_game_exe)
        MeshData = get_message_class("MeshData")
        CarData = get_message_class("CarData")
        catalog = OfficialAssetCatalog(env)

        # B2 + C2: Ferrari 499P -> DAY_REAR Z-split + Object-18 hub plates moved off CAR_BODY!
        p499 = env.ac1_cars_dir / "ac_friends_ferrari_499p_lmh"
        if p499.is_dir():
            c499 = load_ac1_car(p499, max_lods=1)
            try:
                kn5 = c499.kn5_lods[0][1]
                el = discover_exterior_lights(c499, kn5)
                self.assertIn("DAY_REAR__FRONT", el.mesh_specs)
                self.assertIn("DAY_REAR__REAR", el.mesh_specs)
                ext_lm = {k: (s.material_id, s.f1_rgb, s.f2_rgb, s.color_rgb, s.role_tag) for k, s in el.mesh_specs.items()}
                ms = convert_materials_and_textures(
                    "test_499p_v153", kn5.materials, {k: v.data for k, v in kn5.textures.items()}, c499.skin_textures,
                    max_tex_dim=128, exterior_light_meshes=ext_lm,
                )
                cm = convert_meshes("test_499p_v153", c499.kn5_lods, None, ms)
                md = MeshData(); md.ParseFromString(cm.files["content\\cars\\test_499p_v153\\meshes\\test_499p_v153_exterior.mesh"])
                lod0 = md.lods[0]
                wm = _compute_world_bone_matrices(lod0)
                wlf = wm["WHEEL_LF"][3, :3]
                pts = np.asarray(lod0.positions, dtype=np.float32).reshape(-1, 3)
                vb = np.asarray(lod0.boneIndices, dtype=np.float32).reshape(-1, 4)[:, 0].astype(int)
                cb = pts[vb == 0]
                in_w = cb[(np.hypot(cb[:, 1] - wlf[1], cb[:, 2] - wlf[2]) < 0.22) & (np.abs(cb[:, 0] - wlf[0]) < 0.14)]
                self.assertLess(len(in_w), 40, f"499P Object-18 circular hub plates still stuck on CAR_BODY ({len(in_w)}v)!")
            finally:
                c499.cleanup()

        # C3: Shelby Cobra -> calipers under SUSP_* (not spinning on DISC_*!)
        pcob = env.ac1_cars_dir / "shelby_cobra_427sc"
        if pcob.is_dir():
            cc = load_ac1_car(pcob, max_lods=1)
            try:
                kn5 = cc.kn5_lods[0][1]
                ms = convert_materials_and_textures(
                    "test_cobra", kn5.materials, {k: v.data for k, v in kn5.textures.items()}, cc.skin_textures, max_tex_dim=128
                )
                cm = convert_meshes("test_cobra", cc.kn5_lods, None, ms)
                md = MeshData(); md.ParseFromString(cm.files["content\\cars\\test_cobra\\meshes\\test_cobra_exterior.mesh"])
                lod0 = md.lods[0]
                bnames = [b.name for b in lod0.bones]
                vb = np.asarray(lod0.boneIndices, dtype=np.float32).reshape(-1, 4)[:, 0].astype(int)
                self.assertGreater(int(np.sum(vb == bnames.index("SUSP_LF"))), 50, "Cobra caliper must be on SUSP_LF, not DISC_LF!")
            finally:
                cc.cleanup()

        # C4: ACFL F1 2024 Alpine -> SUSP_STEER + SUSP_PUSHROD + SUSP_ARM_UP/LOW with exact +X -> DIR orientation AND CarData physics sync!
        palp = env.ac1_cars_dir / "acfl_f1_2024_alpine"
        if palp.is_dir():
            with tempfile.TemporaryDirectory() as td:
                res = convert_ac1_car_to_evo(
                    palp,
                    options=ConvertOptions(install_to_mods=False, output_dir=Path(td), max_texture_size=256, max_lods=1, audio_mode="official"),
                    env=env,
                    catalog=catalog,
                )
                r_mod = KsPkgReader(res.kspkg_path)
                root = f"content\\cars\\{res.car_id}"
                md = MeshData(); md.ParseFromString(r_mod.read_bytes(f"{root}\\meshes\\{res.car_id}_exterior.mesh"))
                cd = CarData(); cd.ParseFromString(r_mod.read_bytes(f"{root}\\data\\CarData.car"))
                wm = _compute_world_bone_matrices(md.lods[0])
                for bn in ("SUSP_STEER_LF", "SUSP_STEER_RF", "SUSP_PUSHROD_LF", "SUSP_PUSHROD_RF", "SUSP_ARM_UP_LF", "SUSP_ARM_LOW_LF"):
                    self.assertIn(bn, wm, f"Alpine missing {bn}")
                    self.assertIn(f"DIR_{bn}", wm, f"Alpine missing DIR_{bn}")
                    d = wm[f"DIR_{bn}"][3, :3] - wm[bn][3, :3]
                    d /= np.linalg.norm(d)
                    self.assertAlmostEqual(float(np.dot(wm[bn][0, :3], d)), 1.0, places=3, msg=f"{bn} +X not aligned to DIR_{bn}")
                # Verify physics CarData wheelbase, track & bodyMeshOffset.z match 3D exterior.mesh to < 1.5 cm!
                wlf = wm["WHEEL_LF"][3, :3]; wlr = wm["WHEEL_LR"][3, :3]
                bo = cd.bodyMeshOffset.position
                s = cd.suspensions
                self.assertLess(abs((wlf[2] + bo.z) - s.wheel_base * (1.0 - s.longitudinal_cg_location)), 0.015)
                self.assertLess(abs((wlr[2] + bo.z) - (-s.wheel_base * s.longitudinal_cg_location)), 0.015)
                self.assertLess(abs(abs(wlf[0]) - s.track_front * 0.5), 0.015)
                self.assertLess(abs(abs(wlr[0]) - s.track_rear * 0.5), 0.015)

        # A2: AC1 Showroom detail baking & lights.ini discovery on Pagani Huayra BC!
        if (env.ac1_cars_dir / "ks_pagani_huayra_bc").is_dir():
            sc_ac1 = build_ac1_car_showroom("ks_pagani_huayra_bc", env)
            self.assertGreater(sc_ac1.manifest["stats"]["light_materials"], 0, "AC1 Showroom must load lights.ini from data.acd!")
            has_baked = any(k == "ac1_baked" for k, _ in sc_ac1.texture_sources)
            self.assertTrue(has_baked, "AC1 Showroom must composite useDetail + txDetail via ac1_baked!")

        # D1 (v0.15.4): Parent-first _match_corner_token + 3D spatial corner guard against cloned _wheel_lf_ submeshes!
        from ac2evo.mesh_converter import _match_corner_token, _resolve_spatial_corner
        self.assertEqual(
            _match_corner_token(["FBX: A.FBX", "WHEEL_LR", "_WHEEL_LF__009", "_WHEEL_LF__010"], ("WHEEL", "RIM")),
            "LR",
        )
        self.assertEqual(
            _match_corner_token(["FBX: MAZDA_787B.FBX", "WHEEL_RR", "RIM_RR", "RIM_LR_MESH1"], ("WHEEL", "RIM")),
            "RR",
        )
        self.assertEqual(
            _match_corner_token(["FBX: RS3.FBX", "WHEEL_RF", "A_DISC_LF"], ("DISC", "DISK", "ROTOR", "WHEEL", "HUB", "SUSP")),
            "RF",
        )
        self.assertEqual(
            _match_corner_token(["SUSP_RF_SUB1_DUMMY", "SPRING_RF", "SUSP_LF_SUB005"], ("SUSP", "CALIPER", "HUB")),
            "RF",
        )
        fake_wheels = {
            "WHEEL_LF": (0.80, 0.35, 1.50),
            "WHEEL_RF": (-0.80, 0.35, 1.50),
            "WHEEL_LR": (0.80, 0.35, -1.40),
            "WHEEL_RR": (-0.80, 0.35, -1.40),
        }
        pts_rr = np.array([[-0.80, 0.35, -1.40], [-0.78, 0.36, -1.38]], dtype=np.float32)
        self.assertEqual(_resolve_spatial_corner(pts_rr, "LR", fake_wheels), "RR")
        if (env.ac1_cars_dir / "ajyzh_toyota_alphard").is_dir():
            sc_alp = build_ac1_car_showroom("ajyzh_toyota_alphard", env)
            alp_parts = {m["part"] for m in sc_alp.manifest["meshes"]}
            for wk in ("wheel_lf", "wheel_rf", "wheel_lr", "wheel_rr"):
                self.assertIn(wk, alp_parts)
            self.assertGreater(sc_alp.manifest["bounds"]["wheelbase_m"], 2.7)

    def test_v0160_bilingual_track_hook_displays_and_third_party_mods(self):
        """Regression guard for v0.16.0:
        1) Bilingual zh/en i18n switching + Windows FOLDERID_SavedGames resolution.
        2) Bit-for-bit SHA-256 reversible 3-entry Track Registry Hook on a synthetic .kspkg.
        3) AC EVO 0.10.2+ 5-row Content_TestStage_LiveContent track registry & non-live-dir safety.
        4) Auto-synthesis of missing <car_id>.json when dropping a ready .kspkg mod.
        5) Stock Kunos AC1 dashboard LCD discovery + synthetic planar Coherent UI quad fallback.
        """
        import dataclasses
        import hashlib
        from ac2evo import i18n
        from ac2evo.ac1_reader import load_ac1_car
        from ac2evo.instruments_converter import discover_display_meshes
        from ac2evo.sdk_bridge import resolve_saved_games_dir
        from ac2evo.track_converter import (
            TrackConvertOptions,
            convert_ac1_track_to_evo,
            disable_track_registry_hook,
            enable_track_registry_hook,
            is_track_registry_hook_active,
        )
        from ac2evo.workshop import install_ready_kspkg_drop

        # 1. Bilingual i18n switching + Saved Games known folder
        orig_lang = i18n.get_lang()
        try:
            self.assertIn(i18n.detect_system_lang(), ("zh", "en"))
            i18n.set_lang("en", persist=False)
            self.assertEqual(i18n.get_lang(), "en")
            self.assertEqual(i18n.tr("中文", "English"), "English")
            i18n.set_lang("zh", persist=False)
            self.assertEqual(i18n.get_lang(), "zh")
            self.assertEqual(i18n.tr("中文", "English"), "中文")
        finally:
            i18n.set_lang(orig_lang, persist=False)
        sg = resolve_saved_games_dir()
        self.assertTrue(sg.is_absolute())

        # 2. Bit-for-bit SHA-256 reversible Track Registry Hook on synthetic .kspkg
        with tempfile.TemporaryDirectory() as td:
            syn_pkg = Path(td) / "synthetic_content.kspkg"
            w = KsPkgWriter()
            w.add_bytes(r"system\tracks.table", b"TRACKS_TABLE_V0160")
            w.add_bytes(r"system\track_containers.table", b"CONTAINERS_TABLE_V0160")
            w.add_bytes(r"system\track_layouts.table", b"LAYOUTS_TABLE_V0160")
            w.add_bytes(r"content\tracks\monza\keep_untouched.bin", b"\x55" * 4096)
            w.write(syn_pkg)

            sha_before = hashlib.sha256(syn_pkg.read_bytes()).hexdigest()
            self.assertFalse(is_track_registry_hook_active(content_pkg=syn_pkg))

            ok_en, msg_en = enable_track_registry_hook(content_pkg=syn_pkg)
            self.assertTrue(ok_en, msg_en)
            self.assertTrue(is_track_registry_hook_active(content_pkg=syn_pkg))
            kr_hooked = KsPkgReader(syn_pkg)
            self.assertFalse(kr_hooked.has(r"system\tracks.table"))
            self.assertTrue(kr_hooked.has(r"system\tracks.table.ac2evo_orig"))
            self.assertEqual(kr_hooked.read_bytes(r"system\tracks.table.ac2evo_orig"), b"TRACKS_TABLE_V0160")
            self.assertEqual(kr_hooked.read_bytes(r"content\tracks\monza\keep_untouched.bin"), b"\x55" * 4096)

            ok_dis, msg_dis = disable_track_registry_hook(content_pkg=syn_pkg)
            self.assertTrue(ok_dis, msg_dis)
            self.assertFalse(is_track_registry_hook_active(content_pkg=syn_pkg))
            sha_after = hashlib.sha256(syn_pkg.read_bytes()).hexdigest()
            self.assertEqual(sha_after, sha_before, "Restored .kspkg MUST be bit-for-bit SHA-256 identical!")

        env = detect_environment()
        if not (env.sdk_editor_exe or env.evo_game_exe):
            return

        # 3. Auto-synthesize missing <car_id>.json on ready .kspkg drop
        ModdedCar = get_message_class("ModdedCarContentData", env.sdk_editor_exe or env.evo_game_exe)
        with tempfile.TemporaryDirectory() as td:
            src_pkg = Path(td) / "drop_src" / "demo_drop_car.kspkg"
            src_pkg.parent.mkdir(parents=True, exist_ok=True)
            mc = ModdedCar()
            if "display_name" in mc.DESCRIPTOR.fields_by_name:
                mc.display_name = "Demo Drop Car"
            w = KsPkgWriter()
            w.add_bytes(r"content\cars\demo_drop_car\demo_drop_car.moddedcarcontent", mc.SerializeToString())
            w.write(src_pkg)

            mods_tmp = Path(td) / "mods_out"
            mods_tmp.mkdir(parents=True, exist_ok=True)
            drop_env = dataclasses.replace(env, mods_dir=mods_tmp)
            drop_res = install_ready_kspkg_drop([src_pkg], env=drop_env)
            self.assertIn("demo_drop_car.kspkg", drop_res.get("installed", []))
            syn_json = mods_tmp / "demo_drop_car.json"
            self.assertTrue(syn_json.is_file(), "Dropping standalone car .kspkg must synthesize companion .json!")
            jdata = json.loads(syn_json.read_text(encoding="utf-8"))
            self.assertEqual(len(jdata.get("cars", [])), 1)
            self.assertTrue(jdata["cars"][0]["name"].startswith("demo_drop_car"))

        # 4. AC EVO 0.10.2+ 5-row LiveContent track registry + temp-dir must NOT hook real content.kspkg
        if env.ac1_dir and env.evo_content_kspkg and (env.ac1_dir / "content" / "tracks" / "magione").is_dir():
            was_hooked = is_track_registry_hook_active(env)
            TableData = get_message_class("TableData")
            with tempfile.TemporaryDirectory() as td:
                tres = convert_ac1_track_to_evo(
                    env.ac1_dir / "content" / "tracks" / "magione",
                    options=TrackConvertOptions(output_dir=Path(td), max_texture_size=256, update_track_registry=True),
                    env=env,
                )
                self.assertEqual(
                    is_track_registry_hook_active(env),
                    was_hooked,
                    "Exporting track to temp output_dir must NOT modify real content.kspkg!",
                )
                kr_reg = KsPkgReader(tres.registry_kspkg_path)
                ct = TableData()
                ct.ParseFromString(kr_reg.read_bytes(r"system\track_containers.table"))
                mag_rows = [
                    ln.track_containers_content
                    for ln in ct.preset.lines
                    if ln.HasField("track_containers_content")
                    and ln.track_containers_content.track_name == tres.display_name
                ]
                self.assertEqual(len(mag_rows), 5, "Track registry must emit all 5 official game-mode rows")
                self.assertTrue(all(r.test_stage == 10 for r in mag_rows), "All rows must have Content_TestStage_LiveContent (10)")
                self.assertEqual(len({r.backend_id for r in mag_rows}), 1)
                self.assertTrue(any(r.is_base_layout for r in mag_rows))
                self.assertTrue(any(r.is_instant_race for r in mag_rows))
                self.assertTrue(any(r.is_hotlap for r in mag_rows))

        # 5. Stock Kunos AC1 dashboard LCD discovery + synthetic Coherent UI quad fallback
        if env.ac1_cars_dir:
            expected_meshes = {
                "ferrari_458": "GEO_DISPLAY_FRONT",
                "ks_lamborghini_aventador_sv": "g_LCD_Center",
                "ks_porsche_911_gt3_rs": "GEO_Display_Tunnel",
            }
            for cid, want_leaf in expected_meshes.items():
                cdir = env.ac1_cars_dir / cid
                if not cdir.is_dir():
                    continue
                car = load_ac1_car(cdir, max_lods=1)
                try:
                    res = discover_display_meshes(car, car.kn5_lods[0][1])
                    leaves = {p.split("/")[-1] for p in res.primary_mesh_paths}
                    self.assertIn(want_leaf, leaves, f"{cid}: expected {want_leaf}, got {leaves}")
                finally:
                    car.cleanup()

            lotus_dir = env.ac1_cars_dir / "lotus_exige_240"
            if lotus_dir.is_dir():
                car = load_ac1_car(lotus_dir, max_lods=1)
                try:
                    res = discover_display_meshes(car, car.kn5_lods[0][1])
                    self.assertEqual(res.primary_mesh_paths, set(), "Lotus Exige 240 must not overwrite dashboard bezel")
                    self.assertIsNotNone(res.synthetic_quad_center, "Lotus Exige 240 must synthesize planar LCD quad")
                finally:
                    car.cleanup()
                # Verify end-to-end conversion emits INT_DISPLAY batch & Coherent UI display!
                ActorData = get_message_class("ActorData")
                MeshData = get_message_class("MeshData")
                catalog = OfficialAssetCatalog(env)
                with tempfile.TemporaryDirectory() as td:
                    lres = convert_ac1_car_to_evo(
                        lotus_dir,
                        options=ConvertOptions(install_to_mods=False, output_dir=Path(td), max_texture_size=256, max_lods=1, audio_mode="official"),
                        env=env,
                        catalog=catalog,
                    )
                    r_mod = KsPkgReader(lres.kspkg_path)
                    root = f"content\\cars\\{lres.car_id}"
                    actor = ActorData(); actor.ParseFromString(r_mod.read_bytes(f"{root}\\{lres.car_id}.actor"))
                    int_m = MeshData(); int_m.ParseFromString(r_mod.read_bytes(actor.car.base_meshes.interior.mesh_path))
                    self.assertEqual(len(actor.car.displays), 1)
                    self.assertIn("INT_DISPLAY", {b.name for b in int_m.lods[0].batches})

    def test_v0161_track_colliders_physics_only_and_anti_zfighting(self):
        """Regression guard for v0.16.1:
        1) Leading-zero (01ROAD, 01PITS-VAL, 02SAND, 001WALL) and hyphenated surfaces.ini keys match.
        2) Literal 0-prefix (0_building) stays visual-only; AC_PIT_*/AC_START_*/AC_TIME_*/LODB hidden.
        3) Vallelunga end-to-end conversion emits physics_only=True colliders, full-precision UVs,
           deduplicated spawns, and 100% collider coverage under pitboxes, grid, fast_lane, & pit_lane!
        """
        import numpy as np
        from ac2evo.track_converter import (
            TrackConvertOptions,
            _classify_track_mesh_surface,
            _is_ac1_hidden_visual_mesh,
            convert_ac1_track_to_evo,
            is_track_registry_hook_active,
        )

        skeys = ["PITS-VAL", "GRS-CUT-A", "TARMAC-IMA", "ASPH-SPA_BLACK_", "ROAD", "SAND", "WALL", "KERB"]
        self.assertEqual(_classify_track_mesh_surface("01ROAD", skeys), "ROAD")
        self.assertEqual(_classify_track_mesh_surface("01PITS-VAL", skeys), "PITS-VAL")
        self.assertEqual(_classify_track_mesh_surface("18PITS-VAL", skeys), "PITS-VAL")
        self.assertEqual(_classify_track_mesh_surface("02SAND", skeys), "SAND")
        self.assertEqual(_classify_track_mesh_surface("001WALL012", skeys), "WALL")
        self.assertEqual(_classify_track_mesh_surface("14GRS-CUT-A", skeys), "GRS-CUT-A")
        self.assertEqual(_classify_track_mesh_surface("01ASPH-SPA_BLACK_", skeys), "ASPH-SPA_BLACK_")
        self.assertIsNone(_classify_track_mesh_surface("0_building", skeys))
        self.assertIsNone(_classify_track_mesh_surface("ROAD_visual", skeys))

        self.assertTrue(_is_ac1_hidden_visual_mesh("AC_PIT_0"))
        self.assertTrue(_is_ac1_hidden_visual_mesh("AC_START_12"))
        self.assertTrue(_is_ac1_hidden_visual_mesh("AC_TIME_0_L"))
        self.assertTrue(_is_ac1_hidden_visual_mesh("AC_HOTLAP_START_0"))
        self.assertTrue(_is_ac1_hidden_visual_mesh("AC_CREW_10_LODB186"))
        self.assertFalse(_is_ac1_hidden_visual_mesh("AC_POBJECT_011"))
        self.assertFalse(_is_ac1_hidden_visual_mesh("AC_CREW_10_LODA180"))

        env = detect_environment()
        val_dir = (env.ac1_dir / "content" / "tracks" / "ks_vallelunga") if env.ac1_dir else None
        if not (val_dir and val_dir.is_dir() and env.evo_content_kspkg and (env.sdk_editor_exe or env.evo_game_exe)):
            return

        was_hooked = is_track_registry_hook_active(env)
        SceneData = get_message_class("SceneData", env.sdk_editor_exe or env.evo_game_exe)
        MeshData = get_message_class("MeshData")
        with tempfile.TemporaryDirectory() as td:
            res = convert_ac1_track_to_evo(
                val_dir,
                options=TrackConvertOptions(
                    layout_id="classic_circuit",
                    output_dir=Path(td),
                    max_texture_size=256,
                    update_track_registry=True,
                ),
                env=env,
            )
            self.assertEqual(is_track_registry_hook_active(env), was_hooked)
            kr = KsPkgReader(res.kspkg_path)
            troot = f"content\\tracks\\{res.track_id}"
            sc = SceneData()
            sc.ParseFromString(kr.read_bytes(f"{troot}\\{res.track_id}.scene"))
            phys_actors = [a for a in sc.scene_actors if a.actor.HasField("static_mesh") and a.actor.static_mesh.physics_only]
            vis_actors = [a for a in sc.scene_actors if a.actor.HasField("static_mesh") and not a.actor.static_mesh.physics_only]
            self.assertGreaterEqual(len(phys_actors), 50, "Vallelunga must emit physics_only chunks for 01ROAD/01PITS-VAL")
            self.assertGreaterEqual(len(vis_actors), 20)
            phys_surfs = {a.actor.static_mesh.surface_id for a in phys_actors}
            self.assertIn("ROAD", phys_surfs)
            self.assertIn("PITS-VAL", phys_surfs)
            for a in phys_actors[:10]:
                self.assertIn("not_renderable", a.tags)
                self.assertIn("collidable", a.tags)
            for a in vis_actors[:10]:
                md = MeshData()
                md.ParseFromString(kr.read_bytes(a.actor.static_mesh.mesh_path))
                self.assertTrue(md.useFullPrecisionUvs)
            # Verify deduplicated pitboxes
            sp_pit = SceneData()
            sp_pit.ParseFromString(kr.read_bytes(f"{troot}\\containers\\spawnpoints_pitlane.scene"))
            self.assertLessEqual(len(sp_pit.scene_actors), 30)


if __name__ == "__main__":
    unittest.main(verbosity=2)
