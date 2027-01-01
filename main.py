print("Info: Loading modules")
import os, json, base64, struct, UnityPy, io, yaml, re, hashlib, random, traceback
import string, unicodedata
from math import floor, ceil
from zipfile import ZipFile, ZIP_DEFLATED
from pathlib import Path
from UnityPy.helpers.TypeTreeHelper import read_typetree
from UnityPy.helpers.TypeTreeNode import TypeTreeNode
from UnityPy.streams import EndianBinaryReader
os.chdir(Path(__file__).resolve().parent)
import urllib.parse
import urllib.request
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from threading import Thread, Event
try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except:
    pass
print("Info: Modules loaded")

os.makedirs("data", exist_ok=True)
song_ids_path = "data/song_ids.json"
asset_hashes_path = "data/asset_hashes.json"
difficulties_path = "data/difficulties.json"
checked_apk_path = "data/checked_apk.json"

songs = {}
song_ids = set() # song IDs from the last checked APK, used to check for new songs
if os.path.exists(song_ids_path):
    with open(song_ids_path, "r", encoding="utf-8") as f:
        song_ids = set(json.load(f))
new_song_ids = set()
new_charts = set()
changed_charts = set()
asset_hashes = {}
if os.path.exists(asset_hashes_path):
    with open(asset_hashes_path, "r", encoding="utf-8") as f:
        asset_hashes = json.load(f)
difficulties = {}
if os.path.exists(difficulties_path):
    with open(difficulties_path, "r", encoding="utf-8") as f:
        difficulties = json.load(f)
config = {
    "apk_path": "",
    "check_md5": True,
    "illustration_lowres": False,
    "illustration_blur": False,
    "audio_format": "WAV"
}
if os.path.exists("config.json"):
    with open("config.json", "r", encoding="utf-8") as f:
        saved_config = json.load(f)
    if "extra_illustration" in saved_config:
        config["illustration_lowres"] = config["illustration_blur"] = saved_config.pop("extra_illustration")
    config.update(saved_config)
output_indexes = [] # saved as list, to get corresponding index with candidates_listbox

def i32(b,p): return struct.unpack_from("<i",b,p)[0], p+4 # int32
def u32(b,p): return struct.unpack_from("<I",b,p)[0], p+4 # unsigned int32
def f32(b,p): return struct.unpack_from("<f",b,p)[0], p+4 # float32
def utf8(b,p): length, p = u32(b,p); return b[p:p+length].decode("utf-8"), p+length
def utf16(b,p): length, p = u32(b,p); return b[p:p+length].decode("utf-16"), p+length

def sanitize_windows(name):
    return re.sub(r'[\\/:*?"<>|]', '_', name)
def project_path(path):
    try:
        return str(Path(path).resolve().relative_to(Path.cwd()))
    except ValueError:
        return path
def file_info(path):
    stat = os.stat(path)
    return {"path": str(Path(path).resolve()), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
def get_version_code(apk_path):
    path = Path(apk_path)
    if path.suffix.lower() == ".xapk":
        try:
            with ZipFile(path) as zf:
                with zf.open("manifest.json") as f:
                    return int(json.load(f)["version_code"])
        except:
            pass
    match = re.search(r"\((\d+)\)", path.name)
    if match:
        return int(match[1])
    return None
def plural(n): return "s" if n != 1 else ""

class GameZip:
    def __init__(self, path):
        self.zips = []
        self.files = {}
        self.scenes = None
        self.shared_assets_cache = {}
        outer = ZipFile(path)
        self.add_zip(outer)
        if Path(path).suffix.lower() == ".xapk":
            for name in outer.namelist():
                if Path(name).suffix.lower() in [".apk", ".obb"]:
                    data = outer.read(name)
                    self.add_zip(ZipFile(io.BytesIO(data)))
    def add_zip(self, zf):
        self.zips.append(zf)
        for name in zf.namelist():
            self.files[name] = zf
            path, _, index = name.rpartition(".split")
            if path and index.isdecimal():
                parts = self.files.setdefault(path, {})
                if isinstance(parts, dict):
                    parts[int(index)] = name
    def open(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        source = self.files[path]
        if isinstance(source, ZipFile):
            return source.open(path)
        data = io.BytesIO()
        for i in range(len(source)):
            if i not in source:
                raise FileNotFoundError(f"{path}.split{i}")
            name = source[i]
            data.write(self.files[name].read(name))
        data.seek(0)
        return data
    def get_scenes(self):
        if self.scenes is None:
            path = "assets/bin/Data/data.unity3d"
            # In split 1.6.x releases, both the APK and OBB can contain data.unity3d
            files = [archive.read(path) for archive in self.zips if path in archive.namelist()]
            if not files:
                with self.open(path) as f:
                    files.append(f.read())
            self.scenes = UnityPy.load(*files)
        return self.scenes
    def get_shared_assets(self, path):
        if path in self.shared_assets_cache:
            return self.shared_assets_cache[path]
        if path.endswith(".bundle"):
            with self.open(path) as f:
                bundle = UnityPy.load(f.read())
            assets = {name: ref for name, ref in bundle.container.items() if ref.type.name != "Sprite"}
        else:
            scene_path = "assets/bin/Data/" + path
            if scene_path in self.files:
                with self.open(scene_path) as f:
                    scene = UnityPy.Environment().load_file(f.read(), name=path)
                # UnityPy resolves streamed AudioClips in the same environment as the scene
                resource = path.removesuffix(".assets") + ".resource"
                if "assets/bin/Data/" + resource in self.files:
                    with self.open("assets/bin/Data/" + resource) as f:
                        scene.environment.load_file(f.read(), name=resource)
            else:
                scene = self.get_scenes().get_cab(path)
                if scene is None: raise FileNotFoundError(path)
            assets = scene.objects
        self.shared_assets_cache[path] = assets
        return assets
    def get_acb_audio(self, path, cue):
        try:
            import cricodecs
        except ImportError as e:
            raise ImportError("导出 ACB/AWB 音频需要 cricodecs: python -m pip install cricodecs") from e
        if path not in self.shared_assets_cache:
            with self.open(path) as f:
                sheet = cricodecs.acb.load(f.read())
            with self.open(path.removesuffix(".acb") + ".awb") as f:
                bank = cricodecs.awb.load(f.read())
            # the ACB only contains the beginning of each track
            indexes = {}
            for i in range(sheet.waveform_count):
                entry = sheet.waveform_awb_entry(i, bank, prefer_stream_bank=True)
                indexes[sheet.waveform_name(i)] = entry.awb_index
            self.shared_assets_cache[path] = bank, indexes
        bank, indexes = self.shared_assets_cache[path]
        return cricodecs.hca.decode(bank.file_bytes(indexes[cue]))
    def close(self):
        self.scenes = None
        self.shared_assets_cache.clear()
        for zf in self.zips:
            zf.close()
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

class Song:
    def __init__(self):
        self.key = "" # will not be used
        self.name = ""
        self.default_music = ""
        self.music = []
        self.composer = ""
        self.preview_time = 0.0
        self.preview_end_time = 0.0
        self.default_illustration = ""
        self.default_illustration_lowres = ""
        self.default_illustration_blur = ""
        self.illustration = []
        self.illustration_lowres = []
        self.illustration_blur = []
        self.illustrator = ""
        self.levels = []
        self.difficulty = []
        self.charts = []
        self.charter = []

class ToolTip:
    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.window = None
        widget.bind("<Enter>", self.show)
        widget.bind("<Leave>", self.hide)
    def show(self, event=None):
        if self.window:
            return
        x = self.widget.winfo_rootx()
        y = self.widget.winfo_rooty() + self.widget.winfo_height()
        self.window = tk.Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.wm_geometry(f"+{x}+{y}")
        label = ttk.Label(self.window, text=self.text, relief="solid")
        label.grid()
    def hide(self, event=None):
        if self.window:
            self.window.destroy()
            self.window = None

def get_download_data():
    app_id = 165287
    sign_key = "PeCkE6Fu0B10Vm9BKfPfANwCUAn5POcs"
    web_xua = "V=1&PN=WebApp&LANG=zh_CN&VN_CODE=102&PLT=PC"
    app_xua = "V=1&PN=TapTap&LANG=zh_CN&VN_CODE=277000001"

    url = (
        "https://www.taptap.cn/webapiv2/app/v3/button-flag?" +
        urllib.parse.urlencode({"X-UA": web_xua, "ids": app_id, "platform": "android"})
    )
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request) as response:
        data = json.loads(response.read().decode("utf-8"))
    apk_id = data["data"]["list"][0]["list"][0]["download"]["apk_id"]

    url = (
        "https://api.taptapdada.com/apk/v1/detail?" +
        urllib.parse.urlencode({"X-UA": app_xua})
    )
    nonce = "".join(random.choices("abcdefghijklmnopqrstuvwxyz0123456789", k=5))
    params = f"id={apk_id}&nonce={nonce}&time={data['now']}"
    sign = hashlib.md5(f"X-UA={app_xua}&{params}{sign_key}".encode()).hexdigest()
    body = f"{params}&sign={sign}"
    with urllib.request.urlopen(url, data=body.encode("utf-8")) as response:
        result = json.loads(response.read().decode("utf-8"))
    return result["data"]["apk"]

def get_extra_illustrations(song, index):
    paths = {}
    if config["illustration_lowres"]:
        paths["illustrationLowRes"] = song.illustration_lowres[index] or song.default_illustration_lowres
    if config["illustration_blur"]:
        paths["illustrationBlur"] = song.illustration_blur[index] or song.default_illustration_blur
    return {key: path for key, path in paths.items() if path}

def generate_yaml(song, index, audio_format=None):
    if audio_format == None: audio_format = config["audio_format"]
    data = {
        "name": song.name,
        "difficulty": song.difficulty[index],
        "level": song.levels[index] + "  " + ("Lv.?" if song.difficulty[index] == 0 else f"Lv.{floor(song.difficulty[index])}"),
        "charter": song.charter[index],
        "composer": song.composer,
        "illustrator": song.illustrator,
        "chart": "chart.json",
        "format": "pgr",
        "music": f"music.{audio_format.lower()}",
        "illustration": "illustration.jpg",
        "previewStart": song.preview_time,
        "previewEnd": song.preview_end_time
    }
    for key in get_extra_illustrations(song, index):
        data[key] = f"{key}.jpg"
    data = {k: v for k, v in data.items() if v != ""}
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)

def get_song(song_id):
    if song_id in songs:
        return songs[song_id]
    m = re.match(r"^(.*)\.(\d+)$", song_id)
    if m and m.group(1) + ".0" in songs:
        return clone_song(songs[m.group(1) + ".0"], song_id)
    return clone_song(None, song_id)

def clone_song(src, song_id):
    song = Song()
    song.name = song_id.split(".")[0]
    if src:
        song.name = src.name
        song.default_music = src.default_music
        song.default_illustration = src.default_illustration
        song.default_illustration_lowres = src.default_illustration_lowres
        song.default_illustration_blur = src.default_illustration_blur
        song.illustrator = src.illustrator
    songs[song_id] = song
    return song

def add_level(song, level):
    if level not in song.levels:
        song.levels.append(level)
        song.difficulty.append(0.0)
        song.charter.append("")
        song.music.append("")
        song.charts.append("")
        song.illustration.append("")
        song.illustration_lowres.append("")
        song.illustration_blur.append("")

def fill_legacy_metadata(song_groups):
    # some 1.6.x songs list Legacy without its difficulty or charter
    for group in song_groups.values():
        for item in group:
            levels = item["levels"]
            if levels and levels[-1] == "Legacy" and len(item["difficulty"]) == len(item["charter"]) == len(levels) - 1:
                item["difficulty"].append(0.0)
                item["charter"].append("")

def get_data(zf, path, description):
    if path == "":
        raise ValueError(f"Missing {description}")
    if isinstance(path, tuple): # old
        source, key = path
        if source.endswith(".acb"):
            return zf.get_acb_audio(source, key)
        return zf.get_shared_assets(source)[key].read()
    with zf.open(path) as f: # new
        objs = [obj for obj in UnityPy.load(f.read()).objects if obj.type.name not in ["AssetBundle","Sprite"]]
        if len(objs) != 1:
            raise ValueError(f"Expected 1 object in {path}, got {len(objs)}")
        data = objs[0].read()
    return data

def get_content(data, suffix):
    if suffix == ".wav":
        if isinstance(data, bytes): return data
        samples = data.samples
        if len(samples) != 1:
            raise ValueError(f"Expected 1 sample, got {len(samples)}")
        return next(iter(samples.values()))
    if suffix == ".json":
        return data.m_Script.encode()
    if suffix in [".jpg",".png"]:
        buf = io.BytesIO()
        data.image.convert("RGB").save(buf, "JPEG")
        return buf.getvalue()
    raise ValueError(f"Unknown suffix {suffix}")

def convert_audio(content, audio_format):
    if audio_format == "WAV": return content
    if audio_format not in ["OGG", "MP3"]:
        raise ValueError(f"Unknown audio format {audio_format}")
    try:
        import soundfile
    except ImportError as e:
        raise ImportError("OGG/MP3 导出需要 soundfile: python -m pip install soundfile") from e
    buf = io.BytesIO()
    with soundfile.SoundFile(io.BytesIO(content)) as source:
        subtype = "VORBIS" if audio_format == "OGG" else None
        with soundfile.SoundFile(buf, "w", samplerate=source.samplerate, channels=source.channels, format=audio_format, subtype=subtype) as output:
            # large single writes can overflow the native Vorbis encoder's stack
            for block in source.blocks(blocksize=8192, dtype="float32", always_2d=True):
                output.write(block)
    return buf.getvalue()

def parse_catalog(catalog):
    data_key = base64.b64decode(catalog["m_KeyDataString"])
    data_bucket = base64.b64decode(catalog["m_BucketDataString"])
    data_entry = base64.b64decode(catalog["m_EntryDataString"])
    count, p_bucket = u32(data_bucket, 0)
    for _ in range(count):
        p_key, p_bucket = u32(data_bucket, p_bucket)
        typ = data_key[p_key]; p_key += 1
        if typ == 0: # ascii
            key, p_key = utf8(data_key, p_key)
        elif typ == 1: # mixed
            key, p_key = utf16(data_key, p_key)
        elif typ == 4: # integer
            key, p_key = u32(data_key, p_key)
        else:
            raise ValueError(f"Unknown catalog key type {typ}")
        length, p_bucket = u32(data_bucket, p_bucket)
        entries = []
        for _ in range(length):
            index, p_bucket = u32(data_bucket, p_bucket)
            p_entry = 4 + 28 * index
            internal_id, _ = u32(data_entry, p_entry)
            dependency, _ = i32(data_entry, p_entry + 8)
            entries.append((internal_id, dependency))
        yield key, entries

def get_new_track_assets(catalog):
    internal_ids = catalog["m_InternalIds"]
    entries = list(parse_catalog(catalog))
    output = []
    for key, locations in entries:
        # Multiple locations for the same key should point to the same bundle.
        entry = locations[0][1]
        if any(dependency != entry for _, dependency in locations):
            raise ValueError(f"Conflicting bundle dependencies for {key}")
        if entry == -1: continue
        value = entries[entry][0]
        if not isinstance(value, str) or not value.endswith(".bundle"): continue
        if len(value) != 32 + 7:
            value = internal_ids[entry].rsplit("/", 1)[-1]
        if value.endswith(".bundle"):
            output.append((key, "assets/aa/Android/" + value))

    temp = len(output)
    # remove unity GUIDs (half of them are GUIDs)
    output = [i for i in output if not (len(i[0]) == 32 and all(c in "0123456789abcdef" for c in i[0]))]
    if len(output) * 2 != temp:
        raise ValueError(f"Expected half of {temp} catalog entries to be GUIDs, got {temp - len(output)}")
    # remove non-track assets, support April Fools assets without the Assets/Tracks/ prefix (1.6.5)
    output = [(key.removeprefix("Assets/Tracks/"), value) for key, value in output
              if key.startswith("Assets/Tracks/") or re.fullmatch(r"[^/]+\.\d+/[^/]+", key)]
    output = [(key, value) for key, value in output if not key.startswith("#")]
    return output

def get_old_track_assets(zf, catalog, game_information):
    # keep scene locations usable after the Unity environment is closed
    def scene_location(ref):
        file = ref.assetsfile
        name = file.externals[ref.m_FileID - 1].path if ref.m_FileID else file.name
        return name, ref.m_PathID

    entries = list(parse_catalog(catalog))
    bundles = {Path(path).name: path for path in zf.files if path.endswith(".bundle")}
    media = {}
    for key, locations in entries:
        for internal_id, dependency in locations:
            # a scene and its cover can share a key, but only the cover has a bundle dependency
            if dependency == -1: continue
            bundle = entries[dependency][0]
            if bundle in bundles:
                media[key] = (bundles[bundle], catalog["m_InternalIds"][internal_id])

    output = []
    for song in game_information["song"]["mainSongs"]:
        song_id, key = song["songsId"], song["songsKey"]
        for level, ref in song["charts"].items():
            output.append((f"{song_id}/Chart_{level}.json", scene_location(ref)))

        if key not in media:
            key = key.strip("[]") # [PRAW] is stored as PRAW
        if "TrackFile/" + key in media:
            output.append((song_id + "/music.wav", media["TrackFile/" + key]))
        elif "assets/SongsFile.acb" in zf.files:
            # 1.5.3 uses cue names without spaces or ASCII punctuation
            cue = "".join(c for c in unicodedata.normalize("NFKC", key) if not c.isspace() and c not in string.punctuation)
            output.append((song_id + "/music.wav", ("assets/SongsFile.acb", cue)))
        elif song.get("music"):
            output.append((song_id + "/music.wav", scene_location(song["music"])))
        if key in media:
            output.append((song_id + "/Illustration.jpg", media[key]))
        elif song.get("illustration"):
            output.append((song_id + "/Illustration.jpg", scene_location(song["illustration"])))
        if key + "Blur" in media:
            output.append((song_id + "/IllustrationBlur.jpg", media[key + "Blur"]))
    return output

def iter_scene_objects(zf):
    if "assets/bin/Data/globalgamemanagers.assets" in zf.files:
        env = UnityPy.Environment()
        with zf.open("assets/bin/Data/globalgamemanagers.assets") as src:
            # load globalgamemanagers.assets in memory
            env.load_file(src.read(), name="globalgamemanagers.assets")
        level_paths = sorted([path for path in zf.files if re.fullmatch(r"assets/bin/Data/level\d+", path)], key=lambda x: int(x[21:]))
        for level_path in level_paths:
            with zf.open(level_path) as f:
                level = env.load_file(f.read(), name=Path(level_path).name)
            yield from level.objects.values()
    elif "assets/bin/Data/data.unity3d" in zf.files:
        yield from zf.get_scenes().objects

# typetrees extracted using Il2CppDumper and TypeTreeGenerator, from libil2cpp.so and global-metadata.dat
def get_typetree_paths(pattern, version_code):
    def priority(path):
        start, end = map(float, path.stem.split("_")[-2:])
        matches = version_code is not None and start <= version_code <= end
        return matches, start
    return sorted(Path("typetrees").glob(pattern), key=priority, reverse=True)

def load_new_game_information(zf, version_code=None):
    if version_code != None: print(f"Info: Got version code {version_code}")
    objects = []
    for obj in iter_scene_objects(zf):
        if obj.type.name != "MonoBehaviour": continue
        script = obj.read(check_read=False).m_Script
        if script.m_PathID == 0: continue
        try: script_name = script.read().m_Name
        except FileNotFoundError: continue
        if script_name in ("GameInformation", "SongsBase"):
            objects.append((script_name, obj))

    for script_name, obj in objects:
        raw = obj.get_raw_data()
        for path in get_typetree_paths("typetree_*.json", version_code):
            with open(path, encoding="utf-8") as f:
                typetree = json.load(f)
            if script_name not in typetree: continue
            try:
                # omit byte_size to use the slower Python reader, avoiding native UnityPyBoost crashes on mismatched typetrees
                reader = EndianBinaryReader(raw, obj.reader.endian)
                node = TypeTreeNode.from_list(typetree[script_name])
                game_information = read_typetree(node, reader, check_read=False)
                song_groups = game_information["song"]
                if script_name == "SongsBase":
                    if reader.Position != len(raw):
                        raise ValueError("Unsupported SongsBase layout")
                    fill_legacy_metadata(song_groups)
                if not any(song_groups.values()):
                    raise ValueError("No songs found")
                if not all(len(i["difficulty"]) == len(i["charter"]) == len(i["levels"]) for v in song_groups.values() for i in v):
                    raise ValueError("Inconsistent song metadata")
            except (ValueError, EOFError, KeyError, TypeError, AssertionError, struct.error):
                print(f"Info: Typetree {path.name} failed")
                continue
            print(f"Info: Typetree {path.name} succeeded")
            return game_information
    raise ValueError("No compatible typetree found")

def load_old_game_information(zf, version_code=None):
    if version_code != None: print(f"Info: Got version code {version_code}")
    objects = []
    for obj in iter_scene_objects(zf):
        if obj.type.name != "MonoBehaviour": continue
        script = obj.read(check_read=False).m_Script
        if script.m_PathID == 0: continue
        try: script_name = script.read().m_Name
        except FileNotFoundError: continue
        if script_name in ("SongsBase", "SongsInformation", "ChangeChartsWithKey", "TouchToStart"):
            objects.append((script_name, obj))

    for path in get_typetree_paths("old_typetree_*.json", version_code):
        with open(path, encoding="utf-8") as f:
            trees = {name: TypeTreeNode.from_list(nodes) for name, nodes in json.load(f).items()}
        try:
            game_information = parse_old_game_information(objects, trees)
        except (ValueError, EOFError, KeyError, TypeError, AssertionError, struct.error):
            print(f"Info: Typetree {path.name} failed")
            continue
        print(f"Info: Typetree {path.name} succeeded")
        return game_information
    raise ValueError("No compatible old typetree found")

def parse_old_game_information(objects, trees):
    song_difficulties = {}
    song_information = {}
    changed_charts = {}
    intro = None
    for script_name, obj in objects:
        raw = obj.get_raw_data()
        reader = EndianBinaryReader(raw, obj.reader.endian)
        data = read_typetree(trees[script_name], reader, as_dict=False, assetsfile=obj.assets_file, check_read=False)
        # match SongsInformation and ChangeChartsWithKey by their shared GameObject
        owner = (obj.assets_file.name, data.m_GameObject.m_PathID)
        if script_name == "SongsBase":
            if reader.Position != len(raw):
                raise ValueError("Unsupported SongsBase layout")
            for song in data.song.mainSongs + data.song.extraSongs:
                song_difficulties[song.songsKey] = song.difficulty
        elif script_name == "SongsInformation":
            song_information[owner] = data
        elif script_name == "ChangeChartsWithKey":
            changed_charts[owner] = data.charts
        elif script_name == "TouchToStart":
            # a mismatched layout can still read the tutorial with shifted fields
            if not data.level or not data.levelLabel.isdecimal():
                raise ValueError("Invalid tutorial level")
            intro = data

    keys = {song.songsKey or song.songsName for song in song_information.values()}
    if not song_difficulties or intro is None or keys != song_difficulties.keys() or len(keys) != len(song_information):
        raise ValueError("Incomplete scene song metadata")
    if not changed_charts.keys() <= song_information.keys():
        raise ValueError("Changed charts without matching song metadata")
    songs = []
    for owner, data in song_information.items():
        key = data.songsKey or data.songsName
        levels = list(data.levels)
        labels = dict(zip(levels, data.levelLabels, strict=True))
        difficulty = list(song_difficulties[key])
        charter = list(data.charter)
        if not len(difficulty) == len(charter) == len(levels):
            raise ValueError("Inconsistent song metadata")
        charts = {}
        for i, (level, ref) in enumerate(zip(levels, data.charts, strict=True)):
            if not ref.m_PathID: continue
            charts[level] = ref
            charter[i] = charter[i] or data.defaultCharter
        if data.legacyChart.m_PathID:
            levels.append("Legacy")
            labels["Legacy"] = data.legacyLevel
            difficulty.append(0.0)
            charter.append(data.legacyCharter)
            charts["Legacy"] = data.legacyChart
        for level, ref in zip(data.levels, changed_charts.get(owner, [])):
            if not ref.m_PathID: continue
            level += "_Error"
            levels.append(level)
            labels[level] = ""
            difficulty.append(0.0)
            charter.append("")
            charts[level] = ref
        songs.append({
            "songsId": sanitize_windows(key), "songsKey": key, "songsName": data.songsName,
            "composer": data.composer, "illustrator": data.illustrator, "previewTime": data.previewTime,
            "levels": levels, "levelLabels": labels, "difficulty": difficulty, "charter": charter,
            "music": getattr(data, "audio", None),
            "charts": charts
        })
    # use TouchToStart instead of SongsBase to get tutorial
    key = intro.songsName
    songs.append({
        "songsId": sanitize_windows(key), "songsKey": key, "songsName": key,
        "composer": intro.composer, "illustrator": intro.illustrator, "previewTime": 0.0,
        "levels": [intro.level], "levelLabels": {intro.level: intro.levelLabel},
        "difficulty": [float(intro.levelLabel)], "charter": [intro.charter],
        "music": intro.object4 if intro.object4.m_PathID else None,
        "illustration": intro.object5,
        "charts": {intro.level: intro.chart} if intro.chart.m_PathID else {}
    })
    return {"song": {"mainSongs": songs}}

def load_assets(apk_path, check_changes=False):
    with GameZip(apk_path) as zf:
        old_format = "assets/aa/catalog.json" not in zf.files
        if check_changes or old_format:
            new_song_ids.clear()
            new_charts.clear()
            changed_charts.clear()
        if old_format: check_changes = False
        if check_changes:
            current_asset_hashes = {}
            current_difficulties = {}

        catalog_path = "assets/aa/Android/catalog.json" if old_format else "assets/aa/catalog.json"
        with zf.open(catalog_path) as f:
            catalog = json.load(f)
        print("Info: Input files found")

        if old_format:
            game_information = load_old_game_information(zf, get_version_code(apk_path))
            output = get_old_track_assets(zf, catalog, game_information)
        else:
            game_information = load_new_game_information(zf, get_version_code(apk_path))
            output = get_new_track_assets(catalog)

        for group in game_information["song"].values():
            for i in group:
                song_id = i["songsId"]
                song = songs.setdefault(song_id, Song())
                song.key = i["songsKey"]
                song.name = i["songsName"]
                song.difficulty = [round(j,1) for j in i["difficulty"]]
                song.illustrator = i["illustrator"]
                song.charter = i["charter"]
                song.composer = i["composer"]
                song.levels = i["levels"]
                song.music = [""] * len(song.levels)
                song.charts = [""] * len(song.levels)
                song.illustration = [""] * len(song.levels)
                song.illustration_lowres = [""] * len(song.levels)
                song.illustration_blur = [""] * len(song.levels)
                if check_changes and song_id not in song_ids and song_id not in new_song_ids:
                    last_index = next(j for j in range(len(song.difficulty) - 1, -1, -1) if song.difficulty[j] != 0)
                    print(f"Info: New song ID found: [{song.levels[last_index]} {song.difficulty[last_index]:.1f}] {song_id}")
                    new_song_ids.add(song_id)
                song.preview_time = i["previewTime"]
                song.preview_end_time = i.get("previewEndTime", "") # legacy versions missing previewEndTime
                if check_changes:
                    old = difficulties.get(song_id)
                    new = {level: song.difficulty[j] for j,level in enumerate(song.levels)}
                    if old != None:
                        for level,n in new.items():
                            o = old.get(level)
                            if o != n:
                                if o == None or o == 0:
                                    print(f"Info: New level for {song_id}: {level} ({n:.1f})")
                                else:
                                    print(f"Info: Difficulty changed for {song_id} {level}: {o:.1f} -> {n:.1f}")
                    current_difficulties[song_id] = new
        print(f"Info: {len(songs)} songs found")

        # sort output, prioritize 1. in songs 2. alphabetic, prevent special songs being treated earlier than normal songs
        output.sort(key=lambda x: (x[0].split("/")[0] not in songs, x[0]))
        print(f"Info: {len(output)} assets found")

        root.after(0, lambda: progress_bar.config(maximum=len(output), value=0))
        root.after(0, lambda: set_info(f"{'正在检查并加载' if check_changes else '正在加载'}: 0/{len(output)}"))
        for count, (key, path) in enumerate(output, start=1):
            song_id, file_name = key.split("/")
            if check_changes and song_id not in song_ids and song_id not in new_song_ids:
                print(f"Info: New song ID found (asset file): {song_id}")
                new_song_ids.add(song_id)
            song = get_song(song_id)
            suffix = Path(file_name).suffix
            stem = Path(file_name).stem
            if suffix == ".c9Locked": continue

            if suffix == ".wav":
                if file_name == "music.wav":
                    song.default_music = path
                else:
                    match = re.fullmatch(r"music_(.+)\.wav", file_name)
                    if not match:
                        raise ValueError(f"Unknown music file {file_name}")
                    level = match[1] # music_IN.wav -> IN (for Cristalisia)
                    add_level(song, level)
                    song.music[song.levels.index(level)] = path
            elif suffix == ".json":
                match = re.fullmatch(r"Chart(?:_(.+))?\.json", file_name)
                if not match:
                    raise ValueError(f"Unknown chart file {file_name}")
                level = match[1] or "SP" # Chart_IN.json -> IN
                add_level(song, level)
                song.charts[song.levels.index(level)] = path
                if check_changes:
                    data = get_data(zf, path, key)
                    old_hash = asset_hashes.get(key)
                    new_hash = hashlib.sha256(get_content(data, suffix)).hexdigest()
                    if song_id not in new_song_ids and old_hash != new_hash:
                        if old_hash == None:
                            print(f"Info: New asset found: {key}")
                            new_charts.add((song_id, level))
                        else:
                            print(f"Info: Asset changed: {key}")
                            changed_charts.add((song_id, level))
                    current_asset_hashes[key] = new_hash
            elif suffix in [".jpg",".png"]:
                if stem.lower() == "illustration": song.default_illustration = path
                elif stem.lower() == "illustrationlowres": song.default_illustration_lowres = path
                elif stem.lower() == "illustrationblur": song.default_illustration_blur = path
                else:
                    match = re.fullmatch(r"(illustration(?:lowres|blur)?)(?:_(.+))?", stem, re.I)
                    if not match:
                        raise ValueError(f"Unknown illustration file {file_name}")
                    illustration_type, level = match.groups() # Illustration_IN -> IN
                    add_level(song, level)
                    if illustration_type.lower() == "illustration": song.illustration[song.levels.index(level)] = path
                    elif illustration_type.lower() == "illustrationlowres": song.illustration_lowres[song.levels.index(level)] = path
                    elif illustration_type.lower() == "illustrationblur": song.illustration_blur[song.levels.index(level)] = path
            else:
                raise ValueError(f"Unknown suffix {suffix}")
            root.after(0, lambda cnt=count: progress_bar.config(value=cnt))
            root.after(0, lambda cnt=count: set_info(f"{'正在检查并加载' if check_changes else '正在加载'}: {cnt}/{len(output)}"))
    if check_changes:
        if not current_asset_hashes:
            raise ValueError("No charts found")
        current_song_ids = set(songs)
        deleted_song_ids = song_ids - current_song_ids
        with open(song_ids_path, "w", encoding="utf-8") as f:
            json.dump(sorted(current_song_ids), f, ensure_ascii=False, indent=2)
        with open(asset_hashes_path, "w", encoding="utf-8") as f:
            json.dump(current_asset_hashes, f, ensure_ascii=False, indent=2)
        with open(difficulties_path, "w", encoding="utf-8") as f:
            json.dump(current_difficulties, f, ensure_ascii=False, indent=2)
        with open(checked_apk_path, "w", encoding="utf-8") as f:
            json.dump({
                "file": file_info(apk_path),
                "new_song_ids": list(new_song_ids),
                "deleted_song_ids": sorted(deleted_song_ids),
                "new_charts": [list(i) for i in new_charts],
                "changed_charts": [list(i) for i in changed_charts]
            }, f, ensure_ascii=False, indent=2)
        song_ids.clear()
        song_ids.update(current_song_ids)
        asset_hashes.clear()
        asset_hashes.update(current_asset_hashes)
        difficulties.clear()
        difficulties.update(current_difficulties)

def search():
    output_id = id_var.get()
    output_levels = [level for level in level_vars if level_vars[level].get()]
    output_difficulty_min = difficulty_min_var.get()
    output_difficulty_max = difficulty_max_var.get()
    try: output_difficulty_min = ceil(float(output_difficulty_min)*10)/10
    except:
        output_difficulty_min = -float("inf")
        difficulty_min_var.set("")
    try: output_difficulty_max = floor(float(output_difficulty_max)*10)/10
    except:
        output_difficulty_max = float("inf")
        difficulty_max_var.set("")

    song_count = 0
    output_indexes.clear()
    candidates_listbox.delete(0, tk.END)
    for song_id in songs:
        song = songs[song_id]
        if output_id in songs and song_id != output_id: continue # if has exact match, skip all non-exact matches
        if not (output_id.lower() in song_id.lower() or output_id.lower() in song.name.lower()): continue # if output_id is "", it will always return True
        trigger = 0
        for index in range(len(song.levels)):
            level = song.levels[index]
            difficulty = song.difficulty[index]
            is_other = level not in ["EZ", "HD", "IN", "AT"] or difficulty == 0
            if output_levels and not (level in output_levels or (is_other and "Other" in output_levels)): continue
            if not (output_difficulty_min <= difficulty <= output_difficulty_max): continue
            if new_song_var.get() or new_chart_var.get() or changed_chart_var.get():
                if not ((new_song_var.get() and song_id in new_song_ids)
                        or (new_chart_var.get() and (song_id, level) in new_charts)
                        or (changed_chart_var.get() and (song_id, level) in changed_charts)): continue
            if song.charts[index] == "": continue # use "no chart" as filter condition instead of "difficulty = 0"
            output_indexes.append((song_id,index))
            candidates_listbox.insert(tk.END, f"[{level} {difficulty:.1f}] {song.name} ({song_id})")
            trigger = 1
        song_count += trigger
    set_info(f"找到 {song_count} 首曲目 ({len(output_indexes)} 张谱面)")

def clear_search():
    id_var.set("")
    for l in level_vars: level_vars[l].set(False)
    difficulty_min_entry.config(state="normal")
    difficulty_max_entry.config(state="normal")
    difficulty_min_var.set("")
    difficulty_max_var.set("")
    new_song_var.set(False)
    new_chart_var.set(False)
    changed_chart_var.set(False)
    search()

def save_config():
    with open("config.json", "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)

def select_path():
    os.makedirs("input", exist_ok=True)
    apk_path = filedialog.askopenfilename(
        title="选择 APK/XAPK 文件",
        initialdir="input",
        filetypes=[("APK/XAPK 文件", "*.apk *.xapk")]
    )
    if not apk_path: return
    apk_path = project_path(apk_path)
    path_var.set(apk_path)
    config["apk_path"] = apk_path
    save_config()

def set_path():
    apk_path = config["apk_path"]
    path_var.set(apk_path)

def download():
    check_md5 = config["check_md5"]
    set_buttons_state("disabled")

    def worker():
        print("Info: Starting to download")
        root.after(0, lambda: set_info("正在下载"))
        try:
            os.makedirs("input", exist_ok=True)
            download_data = get_download_data()
            download_url = download_data["download"]
            apk_name = sanitize_windows(f"Phigros_{download_data['version_name']}({download_data['version_code']}).apk")
            print(f"Info: APK name: {apk_name}")
            apk_path = os.path.join("input", apk_name)
            if os.path.exists(apk_path):
                replace = False
                event = Event()
                def ask_replace():
                    nonlocal replace
                    replace = messagebox.askyesno("确认", f"已存在文件: {apk_name}, 是否替换？")
                    event.set()
                root.after(0, ask_replace)
                event.wait()
                if not replace:
                    print("Info: Download cancelled")
                    root.after(0, lambda: set_info("已取消下载"))
                    root.after(0, lambda: set_buttons_state("normal"))
                    return
            root.after(0, lambda: progress_bar.config(maximum=100, value=0))
            root.after(0, lambda: set_info("正在下载: 0%"))
            with urllib.request.urlopen(download_url) as response:
                total = download_data["size"]
                downloaded = 0
                if check_md5: file_md5 = hashlib.md5()
                with open(apk_path, "wb") as f:
                    while True:
                        chunk = response.read(1048576)
                        if not chunk: break
                        f.write(chunk)
                        if check_md5: file_md5.update(chunk)
                        downloaded += len(chunk)
                        count = floor(downloaded / total * 100)
                        root.after(0, lambda cnt=count: progress_bar.config(value=cnt))
                        root.after(0, lambda cnt=count: set_info(f"正在下载: {cnt}%"))
            if check_md5 and file_md5.hexdigest().lower() != download_data["md5"].lower():
                raise ValueError(f"Expected MD5 {download_data['md5']}, got {file_md5.hexdigest()}")
            config["apk_path"] = apk_path
            save_config()
        except Exception as e:
            print(f"Error: Failed to download: {type(e).__name__}: {e}")
            traceback.print_exc()
            root.after(0, lambda: set_info("下载失败"))
            root.after(0, lambda: set_buttons_state("normal"))
        else:
            root.after(0, lambda: path_var.set(apk_path))
            print(f"Info: APK downloaded to {apk_path}")
            root.after(0, lambda: set_info(f"已下载: {apk_name}"))
            root.after(0, lambda: set_buttons_state("normal"))
    Thread(target=worker, daemon=True).start()

def load():
    apk_path = path_var.get()
    if not apk_path:
        print("Error loading: empty path")
        set_info("加载失败: 路径为空")
        return
    if not os.path.exists(apk_path):
        print(f"Error loading: APK/XAPK file not found: {apk_path}")
        set_info("加载失败: APK/XAPK 文件不存在")
        return
    try:
        with open(checked_apk_path, "r", encoding="utf-8") as f:
            checked_apk = json.load(f)
            check_changes = checked_apk.get("file") != file_info(apk_path) or "changed_charts" not in checked_apk or "deleted_song_ids" not in checked_apk
            if not check_changes:
                new_song_ids.clear()
                new_song_ids.update(checked_apk.get("new_song_ids", []))
                new_charts.clear()
                new_charts.update([tuple(i) for i in checked_apk.get("new_charts", [])])
                changed_charts.clear()
                changed_charts.update([tuple(i) for i in checked_apk.get("changed_charts", [])])
    except:
        check_changes = True
    songs.clear()
    output_indexes.clear()
    candidates_listbox.delete(0, tk.END)
    set_buttons_state("disabled")

    def worker():
        print("Info: Starting to check and load" if check_changes else "Info: Starting to load")
        root.after(0, lambda: set_info("正在检查并加载" if check_changes else "正在加载"))
        try:
            load_assets(apk_path, check_changes)
        except Exception as e:
            print(f"Error: Failed to load assets: {type(e).__name__}: {e}")
            traceback.print_exc()
            root.after(0, lambda: songs.clear())
            root.after(0, lambda: set_info("加载资源失败"))
            root.after(0, lambda: set_buttons_state("normal"))
        else:
            song_count = sum(1 for song in songs.values() if any(song.charts))
            chart_count = sum(1 for song in songs.values() for chart in song.charts if chart)
            print("Info: Assets loaded")
            print(f"Info: {song_count} song{plural(song_count)} ({chart_count} chart{plural(chart_count)}) found")
            root.after(0, lambda: set_buttons_state("normal"))
            root.after(0, lambda: clear_search()) # to load level_frame
    Thread(target=worker, daemon=True).start()

def export():
    apk_path = path_var.get()
    if not apk_path:
        print("Error exporting: empty path")
        set_info("导出失败: 路径为空")
        return
    if not os.path.exists(apk_path):
        print(f"Error exporting: APK/XAPK file not found: {apk_path}")
        set_info("导出失败: APK/XAPK 文件不存在")
        return
    if not output_indexes:
        print("Error exporting: no candidates found")
        set_info("导出失败: 无候选曲目")
        return
    selection = candidates_listbox.curselection()
    if not selection:
        print("Error exporting: no candidates selected")
        set_info("导出失败: 未选择候选曲目")
        return
    selected_indexes = [output_indexes[i] for i in selection] # selected output_indexes, will not be modified
    audio_format = config["audio_format"]
    set_buttons_state("disabled")

    def worker():
        print("Info: Starting to export")
        root.after(0, lambda: set_info("正在导出"))
        try:
            os.makedirs("output", exist_ok=True)
            root.after(0, lambda: progress_bar.config(maximum=len(selected_indexes), value=0))
            root.after(0, lambda: set_info(f"正在导出: 0/{len(selected_indexes)}"))
            with GameZip(apk_path) as zf:
                for count, (song_id, index) in enumerate(selected_indexes, start=1):
                    song = songs[song_id]
                    data = get_data(zf, song.music[index] or song.default_music, f"music for song {song.name} {song.levels[index]}")
                    output_music = convert_audio(get_content(data, ".wav"), audio_format)
                    data = get_data(zf, song.charts[index], f"chart for song {song.name} {song.levels[index]}")
                    output_chart = get_content(data, ".json")
                    data = get_data(zf, song.illustration[index] or song.default_illustration, f"illustration for song {song.name}")
                    output_illustration = get_content(data, ".jpg")
                    extra_illustrations = {}
                    for key, path in get_extra_illustrations(song, index).items():
                        data = get_data(zf, path, f"{key} for song {song.name}")
                        extra_illustrations[key] = get_content(data, ".jpg")
                    with ZipFile(f"output/[{song.levels[index]} {song.difficulty[index]:.1f}] {sanitize_windows(song.name)} ({song_id}).zip", "w", compression=ZIP_DEFLATED) as output_zf:
                        output_zf.writestr(f"music.{audio_format.lower()}", output_music)
                        output_zf.writestr("chart.json", output_chart)
                        output_zf.writestr("illustration.jpg", output_illustration)
                        for key, content in extra_illustrations.items():
                            output_zf.writestr(f"{key}.jpg", content)
                        output_zf.writestr("info.yml", generate_yaml(song, index, audio_format))
                    root.after(0, lambda cnt=count: progress_bar.config(value=cnt))
                    root.after(0, lambda cnt=count: set_info(f"正在导出: {cnt}/{len(selected_indexes)}"))
        except Exception as e:
            print(f"Error: Failed to export: {type(e).__name__}: {e}")
            traceback.print_exc()
            if isinstance(e, ImportError):
                root.after(0, lambda msg=str(e): messagebox.showerror("缺少可选依赖", msg))
            root.after(0, lambda: set_info("导出失败"))
            root.after(0, lambda: set_buttons_state("normal"))
        else:
            print(f"Info: {len(selected_indexes)} zip file{plural(len(selected_indexes))} written to output/ directory")
            root.after(0, lambda: set_info(f"已导出 {len(selected_indexes)} 张谱面至 output/ 文件夹"))
            root.after(0, lambda: set_buttons_state("normal"))
    Thread(target=worker, daemon=True).start()

def select_candidate(event):
    selection = event.widget.curselection()
    song_count = len({output_indexes[i][0] for i in selection})
    set_info(f"已选择 {song_count} 首曲目 ({len(selection)} 张谱面)")

def select_all():
    if len(candidates_listbox.curselection()) == len(output_indexes):
        candidates_listbox.selection_clear(0, tk.END)
    else:
        candidates_listbox.select_set(0, tk.END)
    selection = candidates_listbox.curselection()
    song_count = len({output_indexes[i][0] for i in selection})
    set_info(f"已选择 {song_count} 首曲目 ({len(selection)} 张谱面)")

def double_click_candidate(event):
    selection = event.widget.nearest(event.y)
    if selection < 0: return
    song_id,index = output_indexes[selection]
    id_var.set(song_id)

def set_info(info):
    info_var.set(info)

def settings():
    window = tk.Toplevel(root)
    window.title("设置")
    window.transient(root)
    window.columnconfigure(0, weight=1)

    def apply():
        config["check_md5"] = check_md5_var.get()
        config["illustration_lowres"] = illustration_lowres_var.get()
        config["illustration_blur"] = illustration_blur_var.get()
        config["audio_format"] = audio_format_var.get()
        save_config()
        window.destroy()

    settings_frame = ttk.Frame(window)
    settings_frame.grid(row=0, column=0, padx=10, pady=10, sticky="w")
    #
    check_md5_var = tk.BooleanVar(value=config["check_md5"])
    check_md5_check = ttk.Checkbutton(settings_frame, text="下载后校验 MD5", variable=check_md5_var)
    check_md5_check.grid(row=0, column=0, sticky="w")
    illustration_lowres_var = tk.BooleanVar(value=config["illustration_lowres"])
    illustration_lowres_check = ttk.Checkbutton(settings_frame, text="导出 LowRes 曲绘", variable=illustration_lowres_var)
    illustration_lowres_check.grid(row=1, column=0, sticky="w")
    illustration_blur_var = tk.BooleanVar(value=config["illustration_blur"])
    illustration_blur_check = ttk.Checkbutton(settings_frame, text="导出 Blur 曲绘", variable=illustration_blur_var)
    illustration_blur_check.grid(row=2, column=0, sticky="w")
    audio_frame = ttk.Frame(settings_frame)
    audio_frame.grid(row=3, column=0, sticky="w")
    ttk.Label(audio_frame, text="导出音频格式: ").grid(row=0, column=0, sticky="w")
    audio_format_var = tk.StringVar(value=config["audio_format"])
    audio_format_combo = ttk.Combobox(audio_frame, textvariable=audio_format_var, values=["WAV", "OGG", "MP3"], state="readonly", width=6)
    audio_format_combo.grid(row=0, column=1, sticky="w")

    setting_buttons_frame = ttk.Frame(window)
    setting_buttons_frame.grid(row=1, column=0, padx=10, pady=(0,10), sticky="ew")
    setting_buttons_frame.columnconfigure(0, weight=1)
    #
    cancel_button = ttk.Button(setting_buttons_frame, text="取消", width=6, command=window.destroy)
    cancel_button.grid(row=0, column=1, sticky="e")
    apply_button = ttk.Button(setting_buttons_frame, text="应用", width=6, command=apply)
    apply_button.grid(row=0, column=2, sticky="e")

    window.update_idletasks()
    x = root.winfo_rootx() + (root.winfo_width() - window.winfo_width()) // 2
    y = root.winfo_rooty() + (root.winfo_height() - window.winfo_height()) // 2
    window.geometry(f"+{x}+{y}")
    window.grab_set()

def set_buttons_state(state):
    path_button.config(state=state)
    download_button.config(state=state)
    load_button.config(state=state)
    settings_button.config(state=state)
    id_entry.config(state=state)
    for child in level_frame.winfo_children():
        child.config(state=state)
    difficulty_min_entry.config(state=state)
    difficulty_max_entry.config(state=state)
    new_song_check.config(state=state)
    new_chart_check.config(state=state)
    changed_chart_check.config(state=state)
    clear_button.config(state=state)
    search_button.config(state=state)
    candidates_listbox.config(state=state)
    select_all_button.config(state=state)
    export_button.config(state=state)

root = tk.Tk()
root.title("Phigros 谱面提取")
root.columnconfigure(0, weight=1)
root.rowconfigure(2, weight=1)

load_frame = ttk.LabelFrame(root, text="加载文件")
load_frame.grid(row=0, column=0, padx=10, pady=10, sticky="ew")
load_frame.columnconfigure(0, weight=1)
#
path_frame = ttk.Frame(load_frame)
path_frame.grid(row=0, column=0, sticky="ew")
path_frame.columnconfigure(0, weight=1)
#
path_var = tk.StringVar()
path_entry = ttk.Entry(path_frame, width=40, textvariable=path_var, state="readonly")
path_entry.grid(row=0, column=0, sticky="ew")
#
load_buttons_frame = ttk.Frame(load_frame)
load_buttons_frame.grid(row=1, column=0, sticky="ew")
load_buttons_frame.columnconfigure(2, weight=1)
#
path_button = ttk.Button(load_buttons_frame, text="选择文件", width=8, command=select_path)
path_button.grid(row=0, column=0, sticky="w")
download_button = ttk.Button(load_buttons_frame, text="下载文件", width=8, command=download)
download_button.grid(row=0, column=1, sticky="w")
ToolTip(download_button, "从TapTap下载apk")
load_button = ttk.Button(load_buttons_frame, text="加载", width=6, command=load)
load_button.grid(row=0, column=3, sticky="e")
ToolTip(load_button, "自动检查并加载曲目列表")

search_frame = ttk.LabelFrame(root, text="搜索曲目")
search_frame.grid(row=1, column=0, padx=10, pady=(0,10), sticky="ew")
search_frame.columnconfigure(1, weight=1)
#
ttk.Label(search_frame, text="曲目名称/ID: ").grid(row=0, column=0, sticky="w")
id_var = tk.StringVar()
id_entry = ttk.Entry(search_frame, width=40, textvariable=id_var)
id_entry.grid(row=0, column=1, columnspan=3, sticky="ew")
id_entry.bind("<Return>", lambda event: search())
#
ttk.Label(search_frame, text="筛选难度: ").grid(row=1, column=0, sticky="w")
level_frame = ttk.Frame(search_frame)
level_frame.grid(row=1, column=1, columnspan=3, sticky="w")
level_vars = {}
for level in ["EZ", "HD", "IN", "AT", "Other"]:
    level_vars[level] = tk.BooleanVar(value=False)
    level_button = ttk.Checkbutton(level_frame, text=level, variable=level_vars[level], command=search)
    level_button.grid(row=0, column=len(level_vars)-1, sticky="w")
    if level == "Other":
        ToolTip(level_button, "Legacy等特殊难度")
#
ttk.Label(search_frame, text="筛选定数: ").grid(row=2, column=0, sticky="w")
difficulty_frame = ttk.Frame(search_frame)
difficulty_frame.grid(row=2, column=1, columnspan=3, sticky="w")
difficulty_min_var = tk.StringVar()
difficulty_min_entry = ttk.Entry(difficulty_frame, justify="center", width=4, textvariable=difficulty_min_var)
difficulty_min_entry.grid(row=0, column=0, sticky="w")
difficulty_min_entry.bind("<Return>", lambda event: search())
ttk.Label(difficulty_frame, text="~").grid(row=0, column=1, sticky="w")
difficulty_max_var = tk.StringVar()
difficulty_max_entry = ttk.Entry(difficulty_frame, justify="center", width=4, textvariable=difficulty_max_var)
difficulty_max_entry.grid(row=0, column=2, sticky="w")
difficulty_max_entry.bind("<Return>", lambda event: search())
#
ttk.Label(search_frame, text="高级筛选: ").grid(row=3, column=0, sticky="w")
misc_frame = ttk.Frame(search_frame)
misc_frame.grid(row=3, column=1, sticky="w")
new_song_var = tk.BooleanVar(value=False)
new_song_check = ttk.Checkbutton(misc_frame, text="新曲", variable=new_song_var, command=search)
new_song_check.grid(row=0, column=0, sticky="w")
ToolTip(new_song_check, "相较上次检查新增的曲目")
new_chart_var = tk.BooleanVar(value=False)
new_chart_check = ttk.Checkbutton(misc_frame, text="新谱", variable=new_chart_var, command=search)
new_chart_check.grid(row=0, column=1, sticky="w")
ToolTip(new_chart_check, "已有曲目中相较上次检查新增的谱面")
changed_chart_var = tk.BooleanVar(value=False)
changed_chart_check = ttk.Checkbutton(misc_frame, text="改谱", variable=changed_chart_var, command=search)
changed_chart_check.grid(row=0, column=2, sticky="w")
ToolTip(changed_chart_check, "已有曲目中相较上次检查发生变化的谱面")
#
clear_button = ttk.Button(search_frame, text="清空", width=6, command=clear_search)
clear_button.grid(row=3, column=2, sticky="e")
search_button = ttk.Button(search_frame, text="搜索", width=6, command=search)
search_button.grid(row=3, column=3, sticky="e")

candidates_frame = ttk.LabelFrame(root, text="候选曲目")
candidates_frame.grid(row=2, column=0, padx=10, pady=(0,10), sticky="nsew")
candidates_frame.columnconfigure(0, weight=1)
candidates_frame.rowconfigure(0, weight=1)
#
candidates_listbox = tk.Listbox(candidates_frame, height=10, selectmode=tk.EXTENDED, exportselection=False)
candidates_listbox.grid(row=0, column=0, sticky="nsew")
candidates_listbox.bind("<<ListboxSelect>>", select_candidate)
candidates_listbox.bind("<Double-Button-1>", double_click_candidate)
candidates_scrollbar = ttk.Scrollbar(candidates_frame, orient="vertical", command=candidates_listbox.yview)
candidates_scrollbar.grid(row=0, column=1, sticky="ns")
candidates_listbox.config(yscrollcommand=candidates_scrollbar.set)

progress_bar = ttk.Progressbar(root)
progress_bar.grid(row=3, column=0, padx=10, pady=(0,10), sticky="ew")

bottom_frame = ttk.Frame(root)
bottom_frame.grid(row=4, column=0, padx=10, pady=(0,10), sticky="ew")
bottom_frame.columnconfigure(1, weight=1)
#
settings_button = ttk.Button(bottom_frame, text="设置", width=6, command=settings)
settings_button.grid(row=0, column=0, sticky="w")
info_var = tk.StringVar()
info_label = ttk.Label(bottom_frame, textvariable=info_var, anchor="center")
info_label.grid(row=0, column=1, sticky="ew")
select_all_button = ttk.Button(bottom_frame, text="全选", width=6, command=select_all)
select_all_button.grid(row=0, column=2, sticky="e")
export_button = ttk.Button(bottom_frame, text="导出", width=6, command=export)
export_button.grid(row=0, column=3, sticky="e")

set_path()
root.mainloop()
