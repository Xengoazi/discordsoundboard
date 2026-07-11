import os
from pathlib import Path

import certifi
from dotenv import load_dotenv


os.environ.setdefault("SSL_CERT_FILE", certifi.where())
os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", override=True)
MUSIC_DIR = BASE_DIR / "music"
TEMP_AUDIO_DIR = BASE_DIR / "temp_audio"

BOT_PREFIX = "!"
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")

TRACKS = {
    "run": "run.mp3",
    "boss": "boss.mp3",
    "black": "black.mp3",
    "danger": "danger.mp3",
    "god": "somebody_get_the_door.mp3",
    "morning": "good morning.mp3",
    "hero": "hero.mp3",
    "annoying": "Annoying.mp3",
    "balls": "ES_147713_Balls of Steel.mp3",
    "violin": "ES_277223_Reflection No. 1 for Solo Violin.mp3",
    "poseidon": "ES_277357_Poseidon.mp3",
    "quartet": "ES_283136_Quartet Gemini_ I. Morning Play.mp3",
    "ascent": "ES_283664_Ascent.mp3",
    "bossfight": "ES_5843_Boss Encountered.mp3",
    "oh": "oh.mp3",
    "something new": "ES_102041_Tell Me Something New (Tigerblood Jewel Remix) (Instrumental Version).mp3",
    "lurking": "ES_140436_Something’s Lurking in the Water.mp3",
    "speed": "ES_142634_Speed Devil.mp3",
    "cookie": "ES_144983_That's the Cookie.mp3",
    "fury": "ES_148881_Synaptic Fury.mp3",
    "six": "ES_150441_Team Six.mp3",
    "soar": "ES_150745_Soar.mp3",
    "south": "ES_15931_Things Went South.mp3",
    "sunshine": "ES_22607_Sunshine Strut.mp3",
    "strings": "ES_253568_Strings and Savories.mp3",
    "grim": "ES_253739_The Grim Reaper.mp3",
    "soul": "ES_254172_A Funny Soul.mp3",
    "unexpected": "ES_277022_Unexpected Outcomes - Arthur Benson.mp3",
    "trailer": "ES_277047_The Trailer.mp3",
    "durango": "ES_277322_Road to Durango - Will Harrison.mp3",
    "homecoming": "ES_277375_Grieg_ Peer Gynt Suite No. 2, Op. 55_ No. 3, Peer Gynt's Homecoming (Stormy Evening on the Sea).mp3",
    "solveig": "ES_277376_Grieg_ Peer Gynt Suite No. 2, Op. 55_ No. 4, Solveig's Song.mp3",
    "charge": "ES_282841_The Final Charge.mp3",
    "nice": "ES_282891_So Good, So Nice.mp3",
    "timeout": "ES_283866_TIME OUT (Instrumental Version) - Andrea Turk.mp3",
    "fast": "ES_284522_Too Fast For The Bandstand (Modern Mix Version) - Golden Age Radio.mp3",
    "snooty": "ES_28857_Snooty Fox.mp3",
    "castle": "ES_4765_A Night at the Castle.mp3",
    "mole": "ES_The Hungarian Mole - Duke Herrington.mp3",
    "rush": "Rush Hour.mp3",
}

# Track volume multipliers. 1.0 is normal volume, 0.5 is half volume,
# and 1.5 is louder. Keywords not listed here use DEFAULT_TRACK_VOLUME.
DEFAULT_TRACK_VOLUME = 1.0
TRACK_VOLUME = {
    "run": 1.0,
    "boss": 0.5,
    "danger": 2.0,
    "god": 0.5,
    "black": 3.0,
    "morning": 1.0,
    "hero": 1.0,
    "annoying": 1.0,
    "balls": 1.0,
    "violin": 1.0,
    "poseidon": 1.0,
    "quartet": 1.0,
    "ascent": 1.0,
    "bossfight": 1.0,
    "oh": 1.0,
    "something new": 1.0,
    "lurking": 1.0,
    "speed": 1.0,
    "cookie": 1.0,
    "fury": 1.0,
    "six": 1.0,
    "soar": 1.0,
    "south": 1.0,
    "sunshine": 1.0,
    "strings": 1.0,
    "grim": 1.0,
    "soul": 1.0,
    "unexpected": 1.0,
    "trailer": 1.0,
    "durango": 1.0,
    "homecoming": 1.0,
    "solveig": 1.0,
    "charge": 1.0,
    "nice": 1.0,
    "timeout": 1.0,
    "fast": 1.0,
    "snooty": 1.0,
    "castle": 1.0,
    "mole": 1.0,
    "rush": 1.0,
}

# Variable playback speed wobble. 0.0 is normal playback, 1.0 uses the
# full random target speed range below.
DEFAULT_SPEED_WOBBLE_AMOUNT = 0.0
TRACK_SPEED_WOBBLE_AMOUNT = {
    "run": 0.0,
    "boss": 0.0,
    "danger": 0.0,
    "god": 1.0,
    "black": 0.0,
    "morning": 0.0,
    "hero": 0.0,
    "annoying": 0.0,
    "balls": 0.0,
    "violin": 0.0,
    "poseidon": 0.0,
    "quartet": 0.0,
    "ascent": 0.0,
    "bossfight": 0.0,
    "oh": 0.0,
    "something new": 0.0,
    "lurking": 0.0,
    "speed": 0.0,
    "cookie": 0.0,
    "fury": 0.0,
    "six": 0.0,
    "soar": 0.0,
    "south": 0.0,
    "sunshine": 0.0,
    "strings": 0.0,
    "grim": 0.0,
    "soul": 0.0,
    "unexpected": 0.0,
    "trailer": 0.0,
    "durango": 0.0,
    "homecoming": 0.0,
    "solveig": 0.0,
    "charge": 0.0,
    "nice": 0.0,
    "timeout": 0.0,
    "fast": 0.0,
    "snooty": 0.0,
    "castle": 0.0,
    "mole": 0.0,
    "rush": 0.0,
}
SPEED_WOBBLE_MIN_CHANGE_SECONDS = 0.45
SPEED_WOBBLE_MAX_CHANGE_SECONDS = 1.5
SPEED_WOBBLE_MIN_TARGET_SPEED = 0.40
SPEED_WOBBLE_MAX_TARGET_SPEED = 2.00
SPEED_WOBBLE_RENDER_SAMPLE_RATE = 48000

VOICE_KEYWORD_ALIASES = {
    "run": ["ran", "ron"],
    "boss": ["bell"],
    "danger": ["dangerous"],
    "god": ["guard"],
    "morning": ["good morning", "mornin", "g'morning"],
    "hero": ["heroes", "zero"],
    "annoying": ["annoying", "annoyed"],
    "balls": ["balls", "ball", "balls of steel", "lock"],
    "violin": ["violin", "reflection"],
    "poseidon": ["poseidon", "possession"],
    "quartet": ["quartet", "morning play"],
    "ascent": ["ascent", "ascend"],
    "bossfight": ["bossfight", "boss fight", "encounter"],
    "oh": ["oh", "o", "whoa"],
    "something new": ["something new"],
    "lurking": ["lurking"],
    "speed": ["speed", "speed devil"],
    "cookie": ["cookie"],
    "fury": ["fury", "synaptic"],
    "six": ["six", "team six"],
    "soar": ["soar"],
    "south": ["south", "went south", "things went south"],
    "sunshine": ["sunshine"],
    "strings": ["strings"],
    "grim": ["grim", "grim reaper"],
    "soul": ["soul", "funny soul"],
    "unexpected": ["unexpected"],
    "trailer": ["trailer"],
    "durango": ["durango"],
    "homecoming": ["homecoming", "peer gynt"],
    "solveig": ["solveig"],
    "charge": ["charge", "final charge"],
    "nice": ["nice", "so nice"],
    "timeout": ["timeout", "time out"],
    "fast": ["fast", "too fast"],
    "snooty": ["snooty"],
    "castle": ["castle", "night at the castle"],
    "mole": ["mole", "hungarian"],
    "rush": ["rush", "rush hour"],
    "stop": ["stopped", "top"],
}

# "vosk" is local/offline keyword recognition once the model is downloaded.
# Use "google" if you want the old cloud recognizer instead.
SPEECH_RECOGNIZER = "vosk"
VOSK_MODEL_DIR = BASE_DIR / "models" / "vosk-model-small-en-us-0.15"
VOSK_SAMPLE_RATE = 16000
VOICE_LISTEN_PHRASE_SECONDS = 3
VOICE_KEYWORD_COOLDOWN_SECONDS = 2
VOICE_MIN_RMS = 300
VOICE_COMMAND_PRE_ROLL_SECONDS = 0.3
VOICE_COMMAND_SILENCE_SECONDS = 0.5
VOICE_COMMAND_MAX_SECONDS = 1.5
VOICE_COMMAND_MIN_SECONDS = 0.5
VOICE_RECOGNITION_WORKERS = 6
VOICE_RECOGNITION_QUEUE_SIZE = 12


