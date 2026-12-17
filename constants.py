data_dir = "../data"

INPUT_DIR_TATUMAKI = "a30_tornado"
INPUT_DIR_KOZUI = "a31_flood"
INPUT_DIR_SEDIMENTS = "a33_sediments"
INPUT_DIR_TSUNAMI = "a40_tsunami"
INPUT_DIR_JISUBERI = "a46_landslip"
INPUT_DIR_SAIGAI = "a48_disaster"
INPUT_DIR_SURGE = "a49_storm_surge"
INPUT_DIR_EARTHQUAKE = "b01_earthquake"
INPUT_DIR_SLOPE = "g04_slope"
INPUT_DIR_REFUGE = "p20_refuge"
INPUT_DIR_TOCHIRIYOU = "l03_landuse"
INPUT_DIR_SHIKUCHOSON = "japan_cities"
OUTPUT_DIR = "seamless_gpkg"

SEAMLESS_FILE_TORNADO = "a30_tornado.gpkg"
SEAMLESS_FILE_FLOOD = "a31_flood.gpkg"
SEAMLESS_FILE_SEDIMENTS = "a33_sediments.gpkg"
SEAMLESS_FILE_TSUNAMI = "a40_tsunami.gpkg"
SEAMLESS_FILE_LANDSLIP = "a46_landslip.gpkg"
SEAMLESS_FILE_DISASTER = "a48_disaster.gpkg"
SEAMLESS_FILE_SURGE = "a49_storm_surge.gpkg"
SEAMLESS_FILE_EARTHQUAKE = "b01_earthquake.gpkg"
SEAMLESS_FILE_SLOPE = "g04_slope.gpkg"
SEAMLESS_FILE_REFUGE = "p20_refuge.gpkg"
SEAMLESS_FILE_LANDUSE = "l03_landuse.gpkg"
SEAMLESS_FILE_LANDUSE_2021 = "l03_landuse_2021.gpkg"
SEAMLESS_FILE_CITIES = "japan_cities.csv"

# risk score field names
# to be as 8 characters to fit to shapefiles with suffixes
field_tornado = "tornado"
field_kozui = "flood"
field_sediments = "sediment"
field_tsunami = "tsunami"
field_jisuberi = "landslip"
field_saigai = "disaster"
field_surge = "surge"
field_tokyo_surge = "tokyo_surge"
field_earthquake = "quake"
field_slope = "slope"
field_refuge = "refuge"
field_landuse = "landuse"
# total hazard score fields
field_hazard_score = "hazard"
field_hazard_rank = "rank"

field_custom = "custom"

GAME_HAZARDS = ("kozui", "sediments", "slope", "tsunami")
ORDINARY_HAZARDS = (*GAME_HAZARDS, "earthquake")
# Classification key -> (label, PDF page). Optional risks require explicit opt-in.
OPTIONAL_HAZARDS = {
    "surge": ("高潮単独", "hmg14"),
    "jisuberi": ("地すべり", "hmg12"),
    "saigai": ("災害危険区域", "hmg13"),
    "custom": ("カスタム", "hmg15"),
}
hazards_ui_names = ORDINARY_HAZARDS
MAP_MIN_VALUE = 0.001

STANDARD_MAP_MAX_ZOOM = 17
HILLSHADE_OPACITY = 0.2  # 透過率80%
RELIEF_OPACITY = 0.6  # 色別標高図を標準地図に重ねる不透明度
