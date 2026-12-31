"""M3 Silver/Gold rules, one hand-built Bronze row per scenario.

The rows below go through the REAL dbt project (scripts/dbt.sh build, data tests included)
on a throwaway DuckDB file, then each test reads one product back. Every DESIGN §6/§7 rule
has a row whose expected outcome is written here by hand, not computed by the SQL under test.
"""

from __future__ import annotations

import csv
import os
import subprocess
from pathlib import Path
from typing import Any

import duckdb
import pytest

from pipeline.extract import BRONZE_COLUMNS

ROOT = Path(__file__).resolve().parent.parent
FRESH = "1700000000"  # 2023-11-14


def gtin(body: str) -> str:
    """Append a valid GS1 check digit, so check-digit warnings only appear where intended."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return body + str((10 - total % 10) % 10)


def code(n: int) -> str:
    return gtin(f"890000000{n:03d}")


# (scenario id, bronze fields). Unset columns are NULL, like an empty OFF cell.
COMPLETE = {"energy-kcal_100g": "100", "proteins_100g": "5"}
# a dry shelf (noodles, oats, biscuits) can't be 100 kcal per 100 g: that is a per-serving label
# (energy-density floor, M6), so scenarios about OTHER rules on such shelves use realistic energy
DENSE = {"energy-kcal_100g": "400", "proteins_100g": "5"}
BUTTERY = {"energy-kcal_100g": "720", "proteins_100g": "0.5"}
# A full butter label (7 of 7 core values known), for the product-family scenarios
BUTTER_LABEL = {
    "energy-kcal_100g": "722", "proteins_100g": "0.5", "fat_100g": "80", "carbohydrates_100g": "0.6",
    "sugars_100g": "0.6", "saturated-fat_100g": "51", "sodium_100g": "0.7", "categories_tags": "en:butters",
}  # fmt: skip
JAM_LABEL = {
    "energy-kcal_100g": "285", "proteins_100g": "0.3", "carbohydrates_100g": "70", "sugars_100g": "68.1",
    "fat_100g": "0.1", "sodium_100g": "0.051", "categories_tags": "en:jams",
}  # fmt: skip
GLUCO_LABEL = {
    "energy-kcal_100g": "454", "proteins_100g": "6.9", "carbohydrates_100g": "77", "sugars_100g": "25",
    "fat_100g": "13", "sodium_100g": "0.3", "categories_tags": "en:biscuits",
}  # fmt: skip
PANEER_LABEL = {
    "energy-kcal_100g": "283", "proteins_100g": "16.1", "fat_100g": "22", "carbohydrates_100g": "2",
    "sugars_100g": "1", "saturated-fat_100g": "14", "sodium_100g": "0.02", "categories_tags": "en:paneer",
}  # fmt: skip
KULFI_LABEL = {
    "energy-kcal_100g": "200", "proteins_100g": "4", "fat_100g": "10", "carbohydrates_100g": "22",
    "sugars_100g": "18", "saturated-fat_100g": "6", "sodium_100g": "0.05", "categories_tags": "en:ice-creams",
}  # fmt: skip
SCENARIOS: dict[str, dict[str, str]] = {
    # --- DESIGN §6.1 normalisation
    "kj_only": {"energy-kj_100g": "418.4", "proteins_100g": "5"},
    "energy_generic_only": {"energy_100g": "836.8", "proteins_100g": "5"},
    "label_kcal_wins": {"energy-kcal_100g": "50", "energy-kj_100g": "999", "proteins_100g": "5"},
    "sodium_grams": {**COMPLETE, "sodium_100g": "0.5"},
    "salt_only": {**COMPLETE, "salt_100g": "1"},
    "sodium_beats_salt": {**COMPLETE, "sodium_100g": "0.2", "salt_100g": "1"},
    "name_fallback": {**COMPLETE, "product_name": "", "generic_name": "Plain dahi"},
    "no_name": {**COMPLETE, "product_name": ""},
    # --- §6.2 hard rules
    "kcal_too_high": {"energy-kcal_100g": "1000", "proteins_100g": "5"},
    "macro_too_high": {"energy-kcal_100g": "400", "proteins_100g": "150"},
    "macro_negative": {**COMPLETE, "fat_100g": "-1"},
    # mass balance (M6): 65 + 1.3 + max(23, 63) = 129 g per 100 g is impossible
    # 20.4 + 1.3 + 98.7 = 120.4 g of core macros per 100 g: quarantined
    "macro_sum_impossible": {
        "energy-kcal_100g": "488",
        "proteins_100g": "20.4",
        "fat_100g": "1.3",
        "carbohydrates_100g": "98.7",
    },
    # only the fibre breaks the balance (65 g protein + 63 g fibre; an oil with 21 g fibre):
    # the fibre is the wrong number, so it becomes unknown and the product stays (M6 review)
    "fibre_breaks_balance": {
        "energy-kcal_100g": "368",
        "proteins_100g": "65",
        "fat_100g": "1.3",
        "carbohydrates_100g": "23",
        "fiber_100g": "63",
    },
    "oil_bogus_fibre": {
        "energy-kcal_100g": "900",
        "proteins_100g": "0",
        "fat_100g": "100",
        "carbohydrates_100g": "0",
        "fiber_100g": "21",
    },
    # exactly at the +5 g tolerance (30 + 25 + 50 = 105) is kept
    "macro_sum_at_limit": {
        "energy-kcal_100g": "550",
        "proteins_100g": "30",
        "fat_100g": "25",
        "carbohydrates_100g": "50",
    },
    "protein_vs_energy": {"energy-kcal_100g": "10", "proteins_100g": "50"},
    "fat_vs_energy": {
        "energy-kcal_100g": "40",
        "proteins_100g": "0",
        "fat_100g": "9.8",
    },  # real Sprite label
    "fat_vs_energy_at_limit": {"energy-kcal_100g": "50", "proteins_100g": "0", "fat_100g": "7.5"},
    "trace_protein_zero_kcal": {"energy-kcal_100g": "0", "proteins_100g": "0.1"},
    "protein_cast_failure": {"energy-kcal_100g": "100", "proteins_100g": "12g"},
    # --- §6.3 tri-state flags; liquid vs solid thresholds (12 g sugar, 350 mg sodium, 3 g sat fat)
    "liquid_milk_over": {
        **COMPLETE,
        "categories_tags": "en:milks",
        "sugars_100g": "12",
        "carbohydrates_100g": "12",
        "sodium_100g": "0.35",
        "saturated-fat_100g": "3",
        "fat_100g": "3.5",
    },
    "solid_biscuit_under": {
        **DENSE,
        "categories_tags": "en:biscuits",
        "sugars_100g": "12",
        "carbohydrates_100g": "60",
        "sodium_100g": "0.35",
        "saturated-fat_100g": "3",
        "fat_100g": "10",
    },
    "nothing_known": {"product_name": "Mystery item"},
    "palm_oil": {**COMPLETE, "ingredients_analysis_tags": "en:palm-oil,en:vegan"},
    "palm_free": {**COMPLETE, "ingredients_analysis_tags": "en:palm-oil-free"},
    "palm_maybe": {**COMPLETE, "ingredients_analysis_tags": "en:may-contain-palm-oil"},
    "palm_content_unknown": {
        **COMPLETE,
        "ingredients_analysis_tags": "en:palm-oil-content-unknown",
    },
    "additives_many": {**COMPLETE, "additives_n": "6", "ingredients_text": "x, y, z"},
    "additives_no_ingredients": {**COMPLETE, "additives_n": "6"},
    "additives_none": {**COMPLETE, "additives_n": "0", "ingredients_text": "milk"},
    "trans_fat": {**COMPLETE, "trans-fat_100g": "0.3"},
    "nova_4": {**COMPLETE, "nova_group": "4"},
    "nova_invalid": {**COMPLETE, "nova_group": "7"},
    # --- review findings (M3): impossible sodium, non-finite numbers, exact boundaries
    "sodium_impossible": {**COMPLETE, "sodium_100g": "146.4"},  # mg typed as g (real case)
    "nan_sugar": {**COMPLETE, "sugars_100g": "nan"},
    "sugar_at_solid_threshold": {**COMPLETE, "sugars_100g": "22.5", "carbohydrates_100g": "60"},
    "sugar_at_liquid_threshold": {
        **COMPLETE,
        "categories_tags": "en:milks",
        "sugars_100g": "11.25",
        "carbohydrates_100g": "12",
    },
    "kcal_at_cap": {"energy-kcal_100g": "950", "proteins_100g": "5"},
    "protein_at_boundary": {"energy-kcal_100g": "100", "proteins_100g": "31.25"},  # 4p = 1.15k + 10
    "fibre_at_6": {**COMPLETE, "fiber_100g": "6", "carbohydrates_100g": "60"},
    "fibre_at_3": {**COMPLETE, "fiber_100g": "3", "carbohydrates_100g": "60"},
    "sat_fat_over_fat": {**COMPLETE, "saturated-fat_100g": "6", "fat_100g": "5"},
    "fibre_over_carbs": {**COMPLETE, "fiber_100g": "15", "carbohydrates_100g": "10"},
    # --- §6.4 good flags and warnings
    "fibre_high": {**COMPLETE, "fiber_100g": "7", "carbohydrates_100g": "60"},
    "fibre_source": {**COMPLETE, "fiber_100g": "4", "carbohydrates_100g": "60"},
    "sugars_over_carbs": {**COMPLETE, "sugars_100g": "20", "carbohydrates_100g": "10"},
    # --- §7 taxonomy precedence
    "tag_priority": {**COMPLETE, "categories_tags": "en:milks,en:flavoured-milks"},
    "override_bournvita": {**COMPLETE, "product_name": "Bournvita", "categories_tags": "en:milks"},
    "override_infant": {
        **COMPLETE,
        "product_name": "Lactogen infant formula",
        "categories_tags": "en:milks",
    },
    "fallback_name_rule": {**COMPLETE, "product_name": "Haldiram Bhujia"},
    "tagged_beats_fallback": {
        **COMPLETE,
        "product_name": "Masala nachos",  # nachos: a fallback-only namkeen word
        "categories_tags": "en:biscuits",
    },
    "unmatched": {**COMPLETE, "product_name": "Assorted gift hamper"},
    "unnormalised_tag": {
        **COMPLETE,
        "product_name": "Muscle fuel",
        "categories_tags": "en:Whey protein",
    },
    "liquid_cap_to_other": {
        "energy-kcal_100g": "463",
        "proteins_100g": "0",
        "product_name": "Red Bull Energy Drink",
        "categories_tags": "en:energy-drinks",
    },
    "liquid_cap_to_solid_rule": {
        "energy-kcal_100g": "400",
        "proteins_100g": "6",
        "product_name": "Choco crunch biscuit",
        "categories_tags": "en:milkshakes",
    },
    "form_redirect": {
        "energy-kcal_100g": "380",
        "proteins_100g": "0",
        "product_name": "Orange energy powder",
        "categories_tags": "en:energy-drinks,en:dried-products-to-be-rehydrated",
    },
    # --- M3 taxonomy expansion: name overrides beat misleading OFF tags
    "dahi_tagged_yogurt": {
        **COMPLETE,
        "product_name": "Plain Dahi",
        "categories_tags": "en:yogurts",
    },
    "ghee_tagged_butter": {**COMPLETE, "product_name": "Cow Ghee", "categories_tags": "en:butters"},
    "chikki_tagged_peanuts": {
        **COMPLETE,
        "product_name": "Peanut Chikki",
        "categories_tags": "en:peanuts",
    },
    "chaas_masala_spice": {**COMPLETE, "product_name": "Chaas Masala 50g"},
    "chaas_drink": {**COMPLETE, "energy-kcal_100g": "25", "product_name": "Masala Chaas"},
    # --- §6.2 shelf sanity floor (Honey 60 g, Jams 40 g)
    "honey_implausible": {
        "energy-kcal_100g": "319",
        "proteins_100g": "0.3",
        "carbohydrates_100g": "79",
        "sugars_100g": "0.9",
        "product_name": "Forest Honey",
        "categories_tags": "en:honeys",
    },
    "honey_plausible": {
        "energy-kcal_100g": "320",
        "proteins_100g": "0.3",
        "carbohydrates_100g": "80",
        "sugars_100g": "78",
        "product_name": "Wild Honey",
        "categories_tags": "en:honeys",
    },
    "jam_sugar_free_claim": {
        "energy-kcal_100g": "60",
        "proteins_100g": "0.5",
        "carbohydrates_100g": "15",
        "sugars_100g": "2",
        "product_name": "Sugar Free Mixed Fruit Jam",
        "categories_tags": "en:jams",
    },
    # --- M6: shelf sodium floor (Noodles 100 mg, exempt plain rice noodles; Makhana: no floor)
    "noodles_zero_sodium": {
        **DENSE,
        "sodium_100g": "0",
        "product_name": "Masala Instant Noodles",
        "categories_tags": "en:instant-noodles",
    },
    "noodles_idiyappam": {
        **DENSE,
        "sodium_100g": "0",
        "product_name": "Idiyappam",
        "categories_tags": "en:noodles",
    },
    "noodles_at_floor": {
        **DENSE,
        "sodium_100g": "0.1",
        "product_name": "Hakka Noodles",
        "categories_tags": "en:noodles",
    },
    "noodles_salty": {
        **DENSE,
        "sodium_100g": "1.2",
        "product_name": "Chicken Noodles",
        "categories_tags": "en:instant-noodles",
    },
    "butter_salted_zero": {
        **BUTTERY,
        "sodium_100g": "0",
        "product_name": "Table Butter",
        "categories_tags": "en:butters",
    },
    "butter_unsalted_zero": {
        **BUTTERY,
        "sodium_100g": "0",
        "product_name": "Unsalted Butter",
        "categories_tags": "en:butters",
    },
    # --- M6: product families (pack sizes of one product)
    "pack_100g": {
        **BUTTER_LABEL,
        "brands": "Khetika",
        "product_name": "Premium Table Butter - 100g",
    },
    "pack_500g": {
        **BUTTER_LABEL,
        "brands": "Khetika, Khetika Foods",
        "product_name": "Premium Table Butter 500 g Pouch",
    },
    "pack_new_recipe": {
        **BUTTER_LABEL,
        "brands": "Khetika",
        "product_name": "Premium Table Butter",
        "proteins_100g": "0.9",
        "last_modified_t": "1700000500",  # the newest label: it is the one ranked
    },  # same name, different label: a newer label version of the same butter
    "pack_lookalike": {**BUTTER_LABEL, "brands": "Khetika", "product_name": "Garlic Herb Spread"},
    # a name that is only the brand says nothing about WHICH product: never a label version
    "brand_only_a": {**BUTTER_LABEL, "brands": "Amul", "product_name": "Amul"},
    "brand_only_b": {**BUTTER_LABEL, "brands": "Amul", "product_name": "Amul", "fat_100g": "60"},
    "pack_sparse_a": {
        **COMPLETE,
        "brands": "Khetika",
        "product_name": "Plain Butter 100g",
        "categories_tags": "en:butters",
        "sodium_100g": "0.7",
    },
    "pack_sparse_b": {
        **COMPLETE,
        "brands": "Khetika",
        "product_name": "Plain Butter 200g",
        "categories_tags": "en:butters",
        "sodium_100g": "0.7",
    },
    # --- M3 review: regressions and per-shelf floor exemptions
    "classic_dahi": {**COMPLETE, "product_name": "Classic Dahi", "categories_tags": "en:yogurts"},
    "fried_moong_dal": {
        "energy-kcal_100g": "550",
        "proteins_100g": "22",
        "fat_100g": "35",
        "product_name": "Moong Dal",
        "categories_tags": "en:pulses",
    },
    "raw_moong_dal": {
        "energy-kcal_100g": "350",
        "proteins_100g": "24",
        "fat_100g": "1.2",
        "product_name": "Moong Dal",
        "categories_tags": "en:pulses",
    },
    "honey_sugar_free_claim": {
        "energy-kcal_100g": "319",
        "proteins_100g": "0.3",
        "sugars_100g": "0.9",
        "product_name": "Sugar Free Honey",
        "categories_tags": "en:honeys",
    },
    "honey_at_floor": {
        "energy-kcal_100g": "300",
        "proteins_100g": "0.3",
        "sugars_100g": "60",
        "carbohydrates_100g": "75",
        "product_name": "Honey",
        "categories_tags": "en:honeys",
    },
    "nut_fruit_mix": {
        "energy-kcal_100g": "550",
        "proteins_100g": "15",
        "sugars_100g": "6",
        "carbohydrates_100g": "20",
        "product_name": "Dry Fruit & Nut Mix",
        "categories_tags": "en:dates",
    },
    "berry_mix_low_sugar": {
        "energy-kcal_100g": "320",
        "proteins_100g": "2",
        "sugars_100g": "8",
        "carbohydrates_100g": "75",
        "product_name": "Berry Mix",
        "categories_tags": "en:raisins",
    },
    # --- podium audit (M6): real products that topped the wrong shelf, one row per bug class
    "whey_cookies_flavour": {
        "energy-kcal_100g": "408",
        "proteins_100g": "79",
        "product_name": "Cookies & Cream Whey Protein",
    },
    "whey_named_by_flavour": {
        "energy-kcal_100g": "382",
        "proteins_100g": "68.6",
        "product_name": "Cookies And Cream",
        "categories_tags": "en:biscuits",
    },
    "soya_chunks_tagged_flour": {
        "energy-kcal_100g": "331",
        "proteins_100g": "52",
        "product_name": "Soya Chunks",
        "categories_tags": "en:flours,en:soybean-flours",
    },
    "idiyappam_tagged_noodles": {
        **COMPLETE,
        "product_name": "Idiyappam",
        "categories_tags": "en:noodles,en:pastas",
    },
    "masala_noodles": {**COMPLETE, "product_name": "Maggi 2-Minute Noodles Masala"},
    "noodle_seasoning": {
        **COMPLETE,
        "product_name": "Maggi Masala-ae-Magic",
        "categories_tags": "en:noodles",
    },
    "dahi_tikki": {**COMPLETE, "product_name": "Masti Dahi Tikki"},
    "paneer_paratha": {**COMPLETE, "product_name": "Paneer Onion Paratha"},
    "cheese_flavour_snack": {**COMPLETE, "product_name": "Chilli Cheese Bhujiya"},
    "raw_poha_tagged_cereal": {
        **COMPLETE,
        "product_name": "Poha Mota",
        "categories_tags": "en:breakfast-cereals",
    },
    "instant_poha": {**COMPLETE, "product_name": "Instant Khatta Meetha Poha"},
    "papad_tagged_bread": {
        **COMPLETE,
        "product_name": "Moong Papad",
        "categories_tags": "en:breads",
    },
    "fried_papad_snack": {
        "energy-kcal_100g": "560",
        "proteins_100g": "10",
        "fat_100g": "35",
        "product_name": "Masala Papad",
        "categories_tags": "en:papadum",
    },
    "aam_papad": {**COMPLETE, "product_name": "Aam Papad", "categories_tags": "en:papadum"},
    # --- like-for-like (M6, user: "I don't want any category rank to be corrupt")
    "pb_powder": {
        "energy-kcal_100g": "475",
        "proteins_100g": "50",
        "product_name": "Pure Peanut Butter Powder",
        "categories_tags": "en:peanut-butters",
    },
    "cocoa_powder_tagged_drink_mix": {
        **COMPLETE,
        "product_name": "Cocoa Powder (Unsweetened)",
        "categories_tags": "en:cocoa-and-chocolate-powders,en:instant-beverages",
    },
    "glucose_powder": {**COMPLETE, "product_name": "Glucon-D Regular"},
    "chewing_gum": {**COMPLETE, "product_name": "Doublemint", "categories_tags": "en:candies"},
    "plant_curd": {
        **COMPLETE,
        "product_name": "Non-Dairy Coconut Curd",
        "categories_tags": "en:yogurts",
    },
    "protein_snack_on_chocolates": {
        "energy-kcal_100g": "470",
        "proteins_100g": "30",
        "product_name": "Chocolate Vanilla Crunch",
        "categories_tags": "en:chocolates",
    },
    # same label, slightly different name (user report: two Kissan jams on Compare)
    "jam_short": {**JAM_LABEL, "brands": "Kissan", "product_name": "fruit jam"},  # sat fat N/A
    "jam_long": {
        **JAM_LABEL,
        "brands": "Kissan",
        "product_name": "kissan mixed fruit jam",
        "saturated-fat_100g": "0",
    },
    "biscuit_g": {**GLUCO_LABEL, "brands": "Parle", "product_name": "Parle-G"},
    "biscuit_g_gold": {**GLUCO_LABEL, "brands": "Parle", "product_name": "Parle-G Gold"},
    # multipack junk in a name (user report: two Marie Gold rows): "5*117g (4)" is a pack count
    "marie_plain": {**GLUCO_LABEL, "brands": "Britannia", "product_name": "Marie gold"},
    "marie_multipack": {
        **GLUCO_LABEL,
        "brands": "Britannia",
        "product_name": "Marie gold 5*117g (4)",
        "proteins_100g": "7.9",  # a different (older or newer) label: a label version
    },
    # one brand spelt two ways (user report: "Super You" and "Superyou" ranked twice)
    "brand_spaced": {
        **GLUCO_LABEL,
        "brands": "Super You",
        "product_name": "Choco Hazelnut Wafer Mini",
    },
    "brand_joined": {
        **GLUCO_LABEL,
        "brands": "SUPERYOU",
        "product_name": "Choco Hazelnut Wafer Mini",
    },
    # one owner, two brands (Mars: Snickers, Bounty); fixture barcodes all share one stem, and
    # with the brand word stripped both names read "miniatures"
    "owner_snickers": {**GLUCO_LABEL, "brands": "Snickers", "product_name": "Snickers Miniatures"},
    "owner_bounty": {**GLUCO_LABEL, "brands": "Bounty", "product_name": "Bounty Miniatures"},
    # OFF lost the brand on one barcode; the barcode stem says it's the same owner
    "brand_missing": {
        **JAM_LABEL,
        "proteins_100g": "0.4",
        "product_name": "Kissan Orange Marmalade",
    },
    "brand_present": {
        **JAM_LABEL,
        "proteins_100g": "0.4",
        "brands": "Kissan",
        "product_name": "Orange Marmalade",
    },
    # user report (10 Dec 2026, AS-IT-IS soy isolate x3): one label typed 377.14 and 377 kcal, the
    # brand spelt "Asitis" and "AS-IT-IS ONE" (lookalike brands, one barcode company prefix)
    "round_typed": {
        **JAM_LABEL,
        "brands": "Asitis",
        "product_name": "Guava Jelly",
        "energy-kcal_100g": "285.4",
    },
    "round_rounded": {**JAM_LABEL, "brands": "AS-IT-IS ONE", "product_name": "Guava Jelly"},
    # a word written apart or together ("Pro Biotic" / "Probiotic"), and a size glued to a
    # word ("Moti125ml"): the same product
    "words_apart": {**PANEER_LABEL, "brands": "Dairyfresh", "product_name": "Pro Biotic Paneer"},
    "words_joined": {**PANEER_LABEL, "brands": "Dairyfresh", "product_name": "Probiotic Paneer"},
    "size_glued": {**KULFI_LABEL, "brands": "Frostee", "product_name": "Malai Kulfi125ml"},
    "size_apart": {**KULFI_LABEL, "brands": "Frostee", "product_name": "Malai Kulfi"},
    # top-20 audit (user report, 10 Dec 2026: "Ice Cream Drink" ranked 2nd on Ice Cream)
    "nameless_tagged": {**DENSE, "product_name": "", "categories_tags": "en:biscuits"},
    "ice_cream_soda": {**COMPLETE, "product_name": "Ice Cream Drink"},
    "paneer_soda": {**COMPLETE, "product_name": "Vibro Paneer Soda"},
    "ice_candy": {**COMPLETE, "product_name": "Mango Ice Candy"},
    "rusk_tagged_bread": {**DENSE, "product_name": "Elaichi Rusk", "categories_tags": "en:breads"},
    "choco_pie": {**DENSE, "product_name": "Orion Choco Pie"},
    "taka_tak_tagged_puffs": {
        **DENSE,
        "product_name": "Taka-tak",
        "categories_tags": "en:puffed-salty-snacks",
    },
    "cheese_momo": {**COMPLETE, "product_name": "Chicken Cheese Momo"},
    "cake_rusk": {**DENSE, "product_name": "Eggless Cake Rusk"},
    "milk_toast": {**DENSE, "product_name": "Chakote Milk Toast", "categories_tags": "en:breads"},
    "toast_cereal": {**DENSE, "product_name": "Cinnamon Toast Crunch Cereal"},
    # a name that is only the brand, same label on two barcodes (Sprite, Nutella)
    "bare_name_a": {**JAM_LABEL, "brands": "Jamco", "product_name": "Jamco"},
    "bare_name_b": {**JAM_LABEL, "brands": "JAMCO", "product_name": "JAMCO"},
    # misshelved products the energy-density flag surfaced (M6): the kind decides the shelf
    "ice_cream_sandwich": {
        **COMPLETE,
        "energy-kcal_100g": "250",
        "product_name": "Cookie And Cream Ice Cream Sandwich",
        "categories_tags": "en:biscuits",
    },
    "chocolate_syrup": {
        **COMPLETE,
        "energy-kcal_100g": "277",
        "product_name": "Chocolate Syrup",
        "categories_tags": "en:chocolates",
    },
    "chocolate_milk_drink": {
        **COMPLETE,
        "energy-kcal_100g": "112",
        "product_name": "Rich Dark Chocolate Drink",
        "categories_tags": "en:chocolates",
    },
    "soy_chocolate_drink": {
        **COMPLETE,
        "energy-kcal_100g": "77",
        "product_name": "Chocolate Soy Beverage",
        "categories_tags": "en:chocolates",
    },
    "kulfi_flavour_shake": {
        **COMPLETE,
        "energy-kcal_100g": "65",
        "product_name": "Malai Kulfi Protein Shake",
    },
    # user report: Budweiser "Magnum" (a beer) landed on Ice Cream via the word "magnum"
    "beer_named_magnum": {
        **COMPLETE,
        "energy-kcal_100g": "60",
        "product_name": "Magnum",
        "categories_tags": "en:alcoholic-beverages,en:beers",
    },
    "magnum_ice_cream": {
        **COMPLETE,
        "energy-kcal_100g": "290",
        "product_name": "Magnum Chocolate Truffle",
        "categories_tags": "en:chocolates",
    },
    "strong_beer": {
        **COMPLETE,
        "energy-kcal_100g": "60",
        "product_name": "Kingfisher Strong Beer",
        "categories_tags": "en:beverages",
    },
    # energy-density floor (M6, user report): per-serving numbers typed as per 100 g
    "ghee_per_serving": {
        "energy-kcal_100g": "45",
        "proteins_100g": "0",
        "carbohydrates_100g": "0",
        "fat_100g": "5",
        "sugars_100g": "0",
        "sodium_100g": "0",
        "saturated-fat_100g": "3",
        "product_name": "Gowardhan Ghee",
        "categories_tags": "en:ghee",
    },
    "biscuit_mixed_label": {  # kcal per 100 g, macros per serving: 4p+4c+9f = 133 << 452
        "energy-kcal_100g": "452",
        "proteins_100g": "2",
        "carbohydrates_100g": "20",
        "fat_100g": "5",
        "product_name": "Marie lite biscuit",
        "categories_tags": "en:biscuits",
    },
    # the macros hold more energy than the label states (real labels, Dec 2026)
    "juice_4_kcal": {  # 12.2 g carbs = 49 kcal; was #1 on Juices
        "energy-kcal_100g": "4",
        "proteins_100g": "0",
        "carbohydrates_100g": "12.2",
        "fat_100g": "0",
        "sugars_100g": "0",
        "product_name": "Storia Mixed fruit juice",
        "categories_tags": "en:fruit-juices",
    },
    "juice_unknown_fat": {  # fat missing: the carbs alone already contradict 4 kcal
        "energy-kcal_100g": "4",
        "proteins_100g": "0",
        "carbohydrates_100g": "12.2",
        "product_name": "Guava fruit juice",
        "categories_tags": "en:fruit-juices",
    },
    "jam_sorbitol": {  # sugar-free: sorbitol (INS 420) has about half of sugar's energy
        "energy-kcal_100g": "134.88",
        "proteins_100g": "0.16",
        "carbohydrates_100g": "66.68",
        "fat_100g": "0",
        "product_name": "Jamun Jam sugar free",
        "ingredients_text": "Jamun Puree (50%), Polyols (INS 420), Thickener (INS 440)",
        "categories_tags": "en:jams",
    },
    "high_fibre_snack": {  # 4*8 + 4*60 + 9*8 = 344 looks too much; minus 30 g fibre it fits
        "energy-kcal_100g": "255",
        "proteins_100g": "8",
        "carbohydrates_100g": "60",
        "fat_100g": "8",
        "fiber_100g": "30",
        "product_name": "Ragi bran biscuit",
        "categories_tags": "en:breads",
    },
    "bread_at_energy_limit": {  # 4 * 100 = 1.25 * 308 + 15 exactly: kept
        "energy-kcal_100g": "308",
        "proteins_100g": "0",
        "carbohydrates_100g": "100",
        "fat_100g": "0",
        "product_name": "Plain white bread",
        "categories_tags": "en:breads",
    },
    "soy_sauce_all_zero": {  # an empty label typed as zeros; was #1 on Soy & Chilli Sauces
        "energy-kcal_100g": "0",
        "proteins_100g": "0",
        "carbohydrates_100g": "0",
        "fat_100g": "0",
        "product_name": "Soya sauce",
        "categories_tags": "en:condiments,en:sauces,en:soy-sauces",
    },
    "basil_seeds_real": {  # macros explain 87% of the kcal (fibre): a real label
        "energy-kcal_100g": "345",
        "proteins_100g": "17.5",
        "carbohydrates_100g": "48",
        "fat_100g": "4.1",
        "product_name": "Basil seeds",
        "categories_tags": "en:chia",
    },
    "shirataki_noodles": {
        "energy-kcal_100g": "6",
        "proteins_100g": "0",
        "carbohydrates_100g": "3",
        "product_name": "Udon Shirataki Noodles",
        "categories_tags": "en:noodles",
    },
    # sodium ceiling (M6, user report): a unit slip (50 mg typed as 50 g) is not "high sodium"
    "curd_unit_slip": {
        **COMPLETE,
        "product_name": "Nandini Curd",
        "categories_tags": "en:curd",
        "sodium_100g": "50",
    },
    "masala_oats_real": {
        **DENSE,
        "product_name": "Masala Oats",
        "categories_tags": "en:rolled-oats",
        "sodium_100g": "2.4",
    },
    # Juices & Drinks split into Juices and Soft Drinks (M6): fizz beats fruit
    "fizzy_apple_tagged_juice": {
        "energy-kcal_100g": "52",
        "proteins_100g": "0",
        "product_name": "Appy Fizz",
        "categories_tags": "en:apple-juices,en:carbonated-drinks",
    },
    "fruit_juice": {
        "energy-kcal_100g": "50",
        "proteins_100g": "0.4",
        "product_name": "Orange Juice",
        "categories_tags": "en:fruit-juices",
    },
    "herbal_tonic": {
        "energy-kcal_100g": "10",
        "proteins_100g": "0",
        "product_name": "Patanjali Amla Juice",
        "categories_tags": "en:fruit-juices",
    },
    "sparkling_water": {
        "energy-kcal_100g": "0",
        "proteins_100g": "0",
        "product_name": "Zero Sparkling Water",
        "categories_tags": "en:carbonated-drinks",
    },
    "real_dark_chocolate": {
        "energy-kcal_100g": "550",
        "proteins_100g": "14.7",
        "product_name": "99% Cacao Dark Chocolate",
        "categories_tags": "en:dark-chocolates",
    },
    # --- M6 review: label versions need the same recipe, and a nameless row never links
    "paneer_regular": {**PANEER_LABEL, "brands": "Milky Mist", "product_name": "Paneer"},
    "paneer_high_protein": {
        **PANEER_LABEL,
        "brands": "Milky Mist",
        "product_name": "Paneer",
        "proteins_100g": "25",
        "fat_100g": "7",
        "carbohydrates_100g": "6.7",
        "energy-kcal_100g": "190",
        "last_modified_t": "1700000900",  # newest: under the old rule it hid the regular paneer
    },
    "kulfi_full": {**KULFI_LABEL, "brands": "Hocco", "product_name": "Malai Kulfi"},
    "kulfi_per_serving": {  # the same label typed per 25 g serving, and newer
        **KULFI_LABEL,
        "brands": "Hocco",
        "product_name": "Malai Kulfi 60ml",
        "energy-kcal_100g": "50",
        "proteins_100g": "1",
        "fat_100g": "2.5",
        "carbohydrates_100g": "5.5",
        "sugars_100g": "4.5",
        "saturated-fat_100g": "1.5",
        "sodium_100g": "0.0125",
        "last_modified_t": "1700000900",
    },
    "unnamed_biscuit_a": {**GLUCO_LABEL, "brands": "Britannia", "product_name": ""},
    "unnamed_biscuit_b": {
        **GLUCO_LABEL,
        "brands": "Britannia",
        "product_name": "",
        "proteins_100g": "5",
        "fat_100g": "20.3",
        "sugars_100g": "37",
        "energy-kcal_100g": "494",
    },
    # --- M6 review: Soft Drinks check sugar against carbs (a floor would hit Diet Coke)
    "cola_regular_zero_sugar": {
        "energy-kcal_100g": "42",
        "proteins_100g": "0",
        "carbohydrates_100g": "10.6",
        "sugars_100g": "0",
        "product_name": "Cola Original Taste",
        "categories_tags": "en:carbonated-drinks",
    },
    "cola_diet": {
        "energy-kcal_100g": "0.4",
        "proteins_100g": "0",
        "carbohydrates_100g": "0",
        "sugars_100g": "0",
        "product_name": "Diet Cola",
        "categories_tags": "en:carbonated-drinks",
    },
    "energy_gel": {
        "energy-kcal_100g": "100",
        "proteins_100g": "0",
        "carbohydrates_100g": "24",
        "sugars_100g": "5",
        "product_name": "Orange Energy Gel",
        "categories_tags": "en:carbonated-drinks",
    },
    "mustard_oil_tagged_condiment": {
        "energy-kcal_100g": "900",
        "proteins_100g": "0",
        "fat_100g": "100",
        "product_name": "Kachi Ghani Mustard Oil",
        "categories_tags": "en:condiments,en:mustards",
    },
    # --- top-20 review (30 Dec 2026): dairy sodium floor (5 mg) and two wrong shelves
    "milk_zero_sodium": {
        **COMPLETE,
        "sodium_100g": "0",
        "product_name": "Toned Milk",
        "categories_tags": "en:milks",
    },
    "curd_sodium_unit_slip": {  # 42 mg typed as 0.042 mg
        **COMPLETE,
        "sodium_100g": "0.000042",
        "product_name": "Thick Dahi",
        "categories_tags": "en:yogurts",
    },
    "milk_at_sodium_floor": {
        **COMPLETE,
        "sodium_100g": "0.005",
        "product_name": "Double Toned Milk",
        "categories_tags": "en:milks",
    },
    "ghee_zero_sodium": {  # pure fat: 0 mg is real, so Ghee has no floor
        "energy-kcal_100g": "897",
        "proteins_100g": "0",
        "sodium_100g": "0",
        "product_name": "Pure Cow Ghee",
        "categories_tags": "en:ghee",
    },
    "hydration_drink_named_coconut_water": {
        "energy-kcal_100g": "10.4",
        "proteins_100g": "0",
        "product_name": "Lemon Coconut Water Lyte",
        "categories_tags": "en:coconut-waters",
    },
    "hydration_drink_tagged_juice": {
        "energy-kcal_100g": "50",
        "proteins_100g": "0",
        "product_name": "Electro Rehydrate Orange Drink",
        "categories_tags": "en:fruit-juices",
    },
    "coconut_water": {
        "energy-kcal_100g": "15",
        "proteins_100g": "0.2",
        "product_name": "Tender Coconut Water",
        "categories_tags": "en:coconut-waters",
    },
    "ketchup_misspelt_chilli": {
        **COMPLETE,
        "product_name": "Hot Sweet Tomato Chill Sauce",
    },
}
IDS = {name: code(i) for i, name in enumerate(SCENARIOS)}
KATAK_BATAK_INGREDIENTS = (
    "Peanut (52%), Wheat Flour (Atta), Corn Starch, Edible Vegetable Oil (Palmolein, Rice Bran), "
    "Sugar, Maltodextrin, Edible Common Salt, Chilli Powder (2.0%), Black Salt, Dehydrated "
    "Vegetable Powder (Garlic, Onion, Lemon (0.4%)), Hydrolyzed Vegetable Protein (Soya), Acidity "
    "Regulator (INS 330), Flavour Enhancer (INS 627, INS 631), Yeast Extract, Oregano, Natural & "
    "Nature Identical Flavouring Substances (Chilli, Lemon), Paprika Extract (INS 160C)"
)
RED_BULL_INGREDIENTS = (
    "Water, Sucrose, Glucose, Acidifier (Citric Acid), Carbon Dioxide, Taurine (0.4%), Acidity "
    "Regulators (Sodium Bicarbonate, Magnesium Carbonate), Flavourings, Colours (Caramel, "
    "Riboflavin), Caffeine (0.03%), Vitamins (Niacin, Pantothenic Acid, B6, B12)."
)
# Barcode edge cases, keyed by the raw code they need.
BARCODE_ROWS = {
    "bad_check_digit": ("8900000009990", COMPLETE),
    "long_barcode": ("8900000000000123", COMPLETE),
    "missing_barcode": ("n/a", COMPLETE),
    # M7c LLM shelf labels. These rows depend on REAL rows of transform/seeds/llm_category_labels.csv:
    # each label's input_md5 was computed from Silver's name_text (lowercased product + generic
    # name), brand and ingredients_text, so the fields below must match that data exactly. If a
    # relabel changes one of these codes, update the row here.
    "llm_shelved": (
        "8906010502164",
        {
            **DENSE,
            "product_name": "Katak Batak - Chilli Lemon",
            "brands": "Balaji Wafers",
            "ingredients_text": KATAK_BATAK_INGREDIENTS,
        },
    ),
    # same barcode, new name: the label was made for "good day (chocochip)"
    "llm_renamed": (
        "8901063004092",
        {**DENSE, "product_name": "Good Day Zing", "brands": "Britannia"},
    ),
    # same name and brand, edited ingredients: the label no longer matches what the LLM saw
    "llm_ingredients_changed": (
        "8906035641350",
        {
            **DENSE,
            "product_name": "Kangla Bujiya",
            "brands": "Kangla food products",
            "ingredients_text": "Besan, Salt, Mirchi, Garlic, Edible Oil",
        },
    ),
    # labelled Sweets, but OFF now tags it: a tag always beats the LLM
    "llm_tag_wins": (
        "8904004405712",
        {
            **DENSE,
            "product_name": "Haldiram's Rasagulla",
            "brands": "Haldiram's",
            "ingredients_text": "Refined Sugar, Water, Milk Solids (Chhana) & Rose Water.",
            "categories_tags": "en:dry-biscuits",
        },
    ),
    "llm_after_liquid_cap": (
        "8901719117060",
        {
            "energy-kcal_100g": "385",
            "proteins_100g": "0",
            "product_name": "Rol a cola",
            "brands": "Parle",
        },
    ),
    "llm_liquid_blocked": (
        "90162602",
        {
            "energy-kcal_100g": "463",
            "proteins_100g": "0",
            "product_name": "Red Bull Energy Drink",
            "generic_name": "Energy drink",
            "brands": "Red Bull",
            "ingredients_text": RED_BULL_INGREDIENTS,
        },
    ),
    "dup_old": (
        "8900000009983",
        {**COMPLETE, "product_name": "Older", "last_modified_t": "1600000000"},
    ),
    "dup_new": (
        "8900000009983",
        {**COMPLETE, "product_name": "Newer", "last_modified_t": "1700000001"},
    ),
    # a NEWER duplicate that breaks a hard rule must not knock out the older valid row
    "dup_clean_old": (
        "8900000009978",
        {**COMPLETE, "product_name": "CleanOld", "last_modified_t": "1600000000"},
    ),
    "dup_broken_new": (
        "8900000009978",
        {
            "energy-kcal_100g": "1000",
            "proteins_100g": "5",
            "product_name": "BrokenNew",
            "last_modified_t": "1800000000",
        },
    ),
    # a real barcode listed in transform/seeds/category_overrides.csv (Mountain Dew)
    "override_mountain_dew": (
        "8902080365043",
        {**COMPLETE, "product_name": "Dew Mountain", "categories_tags": "en:cheeses"},
    ),
}


def bronze_rows() -> list[dict[str, Any]]:
    base = {c: None for c in BRONZE_COLUMNS}
    rows = []
    for name, fields in SCENARIOS.items():
        defaults = {
            "code": IDS[name],
            "product_name": name,
            "countries_tags": "en:india",
            "last_modified_t": FRESH,
        }
        rows.append({**base, **defaults, **fields})
    for name, (raw, fields) in BARCODE_ROWS.items():
        defaults = {
            "code": raw,
            "product_name": name,
            "countries_tags": "en:india",
            "last_modified_t": FRESH,
        }
        rows.append({**base, **defaults, **fields})
    return rows


@pytest.fixture(scope="module")
def warehouse(tmp_path_factory: pytest.TempPathFactory) -> duckdb.DuckDBPyConnection:
    tmp = tmp_path_factory.mktemp("transform")
    bronze = tmp / "bronze.parquet"
    con = duckdb.connect()
    cols = ", ".join(f'"{c}" VARCHAR' for c in BRONZE_COLUMNS)
    con.execute(f"CREATE TABLE b ({cols})")
    placeholders = ", ".join("?" for _ in BRONZE_COLUMNS)
    con.executemany(
        f"INSERT INTO b VALUES ({placeholders})", [list(r.values()) for r in bronze_rows()]
    )
    con.execute(f"COPY b TO '{bronze}' (FORMAT parquet)")
    env = {
        **os.environ,
        "PACKCHECK_DUCKDB_PATH": str(tmp / "wh.duckdb"),
        "PACKCHECK_BRONZE_PATH": str(bronze),
    }
    run = subprocess.run(
        [str(ROOT / "scripts" / "dbt.sh"), "build"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout[-4000:]  # dbt data tests must pass on these rows too
    return duckdb.connect(str(tmp / "wh.duckdb"), read_only=True)


def gold(wh: duckdb.DuckDBPyConnection, scenario: str) -> dict[str, Any]:
    rel = wh.sql("SELECT * FROM gold.gold_products WHERE code = ?", params=[IDS[scenario]])
    rows = rel.fetchall()
    assert len(rows) == 1, f"{scenario} not in gold"
    return dict(zip(rel.columns, rows[0], strict=True))


def rejected(wh: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """{product_name: reason} from the quarantine, read back out of the raw payload."""
    q = "SELECT json_extract_string(payload, '$.product_name'), reason FROM silver.silver_rejects"
    return dict(wh.sql(q).fetchall())


# ----- DESIGN §6.1 normalisation


@pytest.mark.parametrize(
    ("scenario", "kcal"),
    [("kj_only", 100.0), ("energy_generic_only", 200.0), ("label_kcal_wins", 50.0)],
)
def test_kcal_fallback_chain(warehouse, scenario: str, kcal: float) -> None:
    assert gold(warehouse, scenario)["kcal_100g"] == kcal


@pytest.mark.parametrize(
    ("scenario", "mg"),
    [("sodium_grams", 500.0), ("salt_only", 400.0), ("sodium_beats_salt", 200.0)],
)
def test_sodium_is_stored_in_mg_and_sodium_beats_salt(warehouse, scenario: str, mg: float) -> None:
    assert gold(warehouse, scenario)["sodium_mg_100g"] == pytest.approx(mg)


def test_name_fallback(warehouse) -> None:
    assert gold(warehouse, "name_fallback")["name"] == "Plain dahi"
    assert gold(warehouse, "no_name")["name"] == "Unnamed product"


# ----- §6.2 hard rules: quarantined with an enumerated reason, never silently dropped


def test_hard_rules_quarantine_with_reason(warehouse) -> None:
    reasons = rejected(warehouse)
    assert reasons["kcal_too_high"] == "kcal_out_of_range"
    assert reasons["macro_too_high"] == "macro_out_of_range"
    assert reasons["macro_negative"] == "macro_out_of_range"
    assert reasons["macro_sum_impossible"] == "macro_sum_exceeds_100"
    assert "macro_sum_at_limit" not in reasons
    assert "fibre_breaks_balance" not in reasons and "oil_bogus_fibre" not in reasons
    assert reasons["protein_vs_energy"] == "protein_exceeds_energy"
    assert reasons["fat_vs_energy"] == "fat_exceeds_energy"
    assert "fat_vs_energy_at_limit" not in reasons  # 9 x 7.5 = 1.15 x 50 + 10 exactly: kept
    assert reasons["missing_barcode"] == "missing_barcode"
    assert reasons["Older"] == "duplicate_code"


@pytest.mark.parametrize("scenario", ["fibre_breaks_balance", "oil_bogus_fibre"])
def test_fibre_that_breaks_mass_balance_becomes_unknown(warehouse, scenario: str) -> None:
    row = gold(warehouse, scenario)
    assert row["fiber_100g"] is None  # N/A, never the impossible label value
    assert "fibre_breaks_mass_balance" in row["dq_warnings"]
    assert "high_fibre" not in row["good_flags"]  # a bogus value earns no badge


def test_absolute_tolerance_keeps_zero_kcal_trace_protein(warehouse) -> None:
    assert gold(warehouse, "trace_protein_zero_kcal")["is_incomplete"] is False


def test_duplicate_barcode_keeps_the_newest_edit(warehouse) -> None:
    rows = warehouse.sql(
        "SELECT name FROM gold.gold_products WHERE code = '8900000009983'"
    ).fetchall()
    assert rows == [("Newer",)]


def test_unparseable_number_is_na_not_zero_and_counted(warehouse) -> None:
    row = gold(warehouse, "protein_cast_failure")
    assert row["protein_100g"] is None and row["is_incomplete"] is True
    q = "SELECT failed_casts, example FROM silver.silver_cast_failures WHERE source_column = 'proteins_100g'"
    assert warehouse.sql(q).fetchall() == [(1, "12g")]


def test_missing_core_macros_stay_null_and_incomplete(warehouse) -> None:
    row = gold(warehouse, "nothing_known")
    assert row["kcal_100g"] is None and row["protein_100g"] is None  # N/A, never 0
    assert row["is_incomplete"] is True


# ----- §6.3 tri-state red flags


ALL_FLAGS = [
    "high_sugar", "high_sodium", "high_sat_fat", "ultra_processed",
    "contains_palm_oil", "contains_trans_fat", "high_additives",
]  # fmt: skip


def test_every_flag_is_unknown_when_its_input_is_missing(warehouse) -> None:
    row = gold(warehouse, "nothing_known")
    assert row["red_flags"] == [] and row["unknown_flags"] == ALL_FLAGS


def test_liquid_thresholds_are_per_100ml(warehouse) -> None:
    liquid, solid = gold(warehouse, "liquid_milk_over"), gold(warehouse, "solid_biscuit_under")
    assert liquid["is_liquid"] and not solid["is_liquid"]
    for flag in ("high_sugar", "high_sodium", "high_sat_fat"):  # same values, different verdicts
        assert flag in liquid["red_flags"] and flag not in liquid["unknown_flags"]
        assert flag not in solid["red_flags"] and flag not in solid["unknown_flags"]


@pytest.mark.parametrize(
    ("scenario", "state"),
    [("palm_oil", "red"), ("palm_free", "clean"), ("palm_maybe", "unknown"),
     ("palm_content_unknown", "unknown"), ("sodium_grams", "unknown")],  # last: no palm tag at all
)  # fmt: skip
def test_palm_oil_is_tri_state(warehouse, scenario: str, state: str) -> None:
    row = gold(warehouse, scenario)
    red, unknown = (
        "contains_palm_oil" in row["red_flags"],
        "contains_palm_oil" in row["unknown_flags"],
    )
    assert (red, unknown) == {
        "red": (True, False),
        "clean": (False, False),
        "unknown": (False, True),
    }[state]


@pytest.mark.parametrize(
    ("scenario", "state"),
    [
        ("additives_many", "red"),
        ("additives_no_ingredients", "unknown"),
        ("additives_none", "clean"),
    ],
)
def test_additives_need_an_ingredient_list(warehouse, scenario: str, state: str) -> None:
    row = gold(warehouse, scenario)
    red, unknown = "high_additives" in row["red_flags"], "high_additives" in row["unknown_flags"]
    assert (red, unknown) == {
        "red": (True, False),
        "clean": (False, False),
        "unknown": (False, True),
    }[state]


def test_trans_fat_and_nova(warehouse) -> None:
    assert "contains_trans_fat" in gold(warehouse, "trans_fat")["red_flags"]
    assert "ultra_processed" in gold(warehouse, "nova_4")["red_flags"]
    invalid = gold(warehouse, "nova_invalid")
    assert invalid["nova_group"] is None  # would violate the Postgres CHECK (1-4)
    assert (
        "ultra_processed" in invalid["unknown_flags"]
        and "invalid_nova_group" in invalid["dq_warnings"]
    )


# ----- §6.4 good flags and warnings


def test_fibre_badges_and_missing_fibre_is_not_unknown(warehouse) -> None:
    assert gold(warehouse, "fibre_high")["good_flags"] == ["high_fibre"]
    assert gold(warehouse, "fibre_source")["good_flags"] == ["source_of_fibre"]
    no_fibre = gold(warehouse, "sodium_grams")
    assert no_fibre["good_flags"] == [] and no_fibre["fiber_100g"] is None


def test_warnings_keep_the_row(warehouse) -> None:
    assert "sugars_exceed_carbs" in gold(warehouse, "sugars_over_carbs")["dq_warnings"]
    by_name = dict(warehouse.sql("SELECT name, dq_warnings FROM gold.gold_products").fetchall())
    assert "bad_check_digit" in by_name["bad_check_digit"]
    assert "nonstandard_barcode_length" in by_name["long_barcode"]
    assert gold(warehouse, "kj_only")["dq_warnings"] == []  # valid GTIN: no false warning


# ----- §7 taxonomy precedence


@pytest.mark.parametrize(
    ("scenario", "category", "source"),
    [
        ("tag_priority", "Flavoured Milk", "off_tag"),  # flavoured-milks (85) beats milks (70)
        ("override_bournvita", "Health Drink Mixes", "name_rule"),  # brand override beats en:milks
        ("override_infant", "Other", "name_rule"),  # infant food is never ranked
        ("fallback_name_rule", "Namkeen", "name_rule"),  # no tag -> name rule
        ("tagged_beats_fallback", "Biscuits", "off_tag"),  # a tag beats a fallback rule
        ("unmatched", "Other", "none"),
        ("unnormalised_tag", "Protein Powders", "off_tag"),  # 'en:Whey protein' -> en:whey-protein
        ("liquid_cap_to_other", "Other", "none"),  # 463 kcal "drink", no solid rule
        ("liquid_cap_to_solid_rule", "Biscuits", "name_rule"),  # 400 kcal "milkshake"
        ("form_redirect", "Health Drink Mixes", "off_tag"),  # powder tag beats the drink tag
        ("dahi_tagged_yogurt", "Curd", "name_rule"),  # OFF tags most dahi en:yogurts
        ("ghee_tagged_butter", "Ghee", "name_rule"),  # OFF tags ghee en:butters
        ("chikki_tagged_peanuts", "Sweets", "name_rule"),  # chikki is a sweet, not nuts
        ("chaas_masala_spice", "Other", "none"),  # a spice blend, not the drink
        ("chaas_drink", "Buttermilk", "name_rule"),
        ("classic_dahi", "Curd", "name_rule"),  # 'lassi' must not match inside 'classic'
        ("fried_moong_dal", "Namkeen", "cap_reroute"),  # fat cap: fried, not raw dal
        ("raw_moong_dal", "Dal & Pulses", "off_tag"),
        # podium audit (M6)
        ("whey_cookies_flavour", "Protein Powders", "name_rule"),  # 'cookies' is the flavour
        ("whey_named_by_flavour", "Protein Powders", "cap_reroute"),  # protein cap: 68.6 g > 50
        ("soya_chunks_tagged_flour", "Soya Chunks", "name_rule"),  # the name beats a wrong tag
        ("idiyappam_tagged_noodles", "Other", "name_rule"),  # raw staple, like raw poha
        ("masala_noodles", "Noodles", "name_rule"),  # 'masala' flavour is still noodles
        ("noodle_seasoning", "Other", "name_rule"),  # the seasoning sachet is not
        ("dahi_tikki", "Other", "none"),  # a frozen snack, not curd
        ("paneer_paratha", "Breads", "name_rule"),
        ("cheese_flavour_snack", "Namkeen", "name_rule"),
        ("raw_poha_tagged_cereal", "Other", "name_rule"),  # raw poha: no apples-to-apples shelf
        ("instant_poha", "Ready-to-Eat & Instant Mixes", "name_rule"),
        ("papad_tagged_bread", "Papad", "name_rule"),  # its own shelf, ranked by sodium
        ("fried_papad_snack", "Namkeen", "cap_reroute"),  # Papad fat cap: 35 g > 10
        ("aam_papad", "Sweets", "name_rule"),  # mango leather, not papad
        ("pb_powder", "Other", "name_rule"),  # defatted powder is not peanut butter
        ("cocoa_powder_tagged_drink_mix", "Other", "name_rule"),  # a baking ingredient
        ("glucose_powder", "Other", "name_rule"),  # glucose, not a malted health drink
        ("chewing_gum", "Other", "name_rule"),  # sugar-free gum must not top Sweets
        ("plant_curd", "Other", "name_rule"),  # a substitute, not dairy curd
        ("protein_snack_on_chocolates", "Other", "cap_reroute"),  # protein cap: 30 g > 20
        ("real_dark_chocolate", "Chocolates", "off_tag"),  # 14.7 g: under the cap
        ("ice_cream_sandwich", "Ice Cream & Frozen Desserts", "name_rule"),  # cookie is the filling
        ("chocolate_syrup", "Other", "name_rule"),  # a topping, not a chocolate
        ("chocolate_milk_drink", "Flavoured Milk", "name_rule"),
        ("soy_chocolate_drink", "Other", "name_rule"),  # a plant-based drink
        ("kulfi_flavour_shake", "Ready-to-Drink Shakes", "name_rule"),  # kulfi is the flavour
        ("beer_named_magnum", "Other", "none"),  # "magnum" alone is a brand word, not ice cream
        ("magnum_ice_cream", "Ice Cream & Frozen Desserts", "name_rule"),
        ("strong_beer", "Other", "name_rule"),  # alcohol is never ranked
        ("fizzy_apple_tagged_juice", "Soft Drinks", "off_tag"),  # carbonated beats juice
        ("fruit_juice", "Juices", "off_tag"),
        ("herbal_tonic", "Other", "name_rule"),  # a herbal dose, not a fruit juice
        ("sparkling_water", "Other", "name_rule"),  # water: 0 kcal would top lowest sugar
        ("mustard_oil_tagged_condiment", "Other", "name_rule"),
        # electrolyte drinks, not juice: they'd win "lowest calories" on Juices
        ("hydration_drink_named_coconut_water", "Other", "name_rule"),
        ("hydration_drink_tagged_juice", "Other", "name_rule"),
        ("coconut_water", "Juices", "name_rule"),  # plain coconut water stays
        ("ketchup_misspelt_chilli", "Ketchup & Tomato Sauces", "name_rule"),
    ],
)
def test_classification_precedence(warehouse, scenario: str, category: str, source: str) -> None:
    row = gold(warehouse, scenario)
    assert (row["category"], row["category_source"]) == (category, source)


def test_sugar_floor_makes_implausible_sugar_unknown(warehouse) -> None:
    """Honey at 0.9 g sugar / 319 kcal is a data error: unknown, never 'low sugar' (DESIGN §6.2)."""
    bad = gold(warehouse, "honey_implausible")
    assert bad["category"] == "Honey"
    assert "implausible_low_sugar" in bad["dq_warnings"]
    assert "high_sugar" in bad["unknown_flags"] and "high_sugar" not in bad["red_flags"]
    ok = gold(warehouse, "honey_plausible")
    assert "implausible_low_sugar" not in ok["dq_warnings"] and "high_sugar" in ok["red_flags"]
    claim = gold(warehouse, "jam_sugar_free_claim")  # a sugar-free claim is exempt
    assert claim["category"] == "Jams"
    assert "implausible_low_sugar" not in claim["dq_warnings"]
    assert "high_sugar" not in claim["unknown_flags"] + claim["red_flags"]


@pytest.mark.parametrize(
    ("scenario", "implausible"),
    [
        ("honey_sugar_free_claim", True),  # a claim can't explain 0.9 g sugar in HONEY
        ("honey_at_floor", False),  # exactly at the floor is plausible (strict <)
        ("nut_fruit_mix", False),  # nuts legitimately pull a dry-fruit mix below the floor
        ("berry_mix_low_sugar", True),  # 'mix' alone is not an excuse: berries are sugar
    ],
)
def test_sugar_floor_exemptions_are_per_shelf(warehouse, scenario: str, implausible: bool) -> None:
    row = gold(warehouse, scenario)
    assert ("implausible_low_sugar" in row["dq_warnings"]) is implausible
    assert ("high_sugar" in row["unknown_flags"]) is implausible


@pytest.mark.parametrize(
    ("scenario", "implausible"),
    [
        ("noodles_zero_sodium", True),  # instant masala noodles can't be salt-free
        ("noodles_idiyappam", False),  # plain idiyappam really is ~0 mg: exempt by name
        ("noodles_at_floor", False),  # exactly 100 mg is plausible (strict <)
        ("noodles_salty", False),  # 1,200 mg: above the floor, and a real red flag
        ("butter_salted_zero", True),
        ("butter_unsalted_zero", False),
    ],
)
def test_sodium_floor_makes_implausible_sodium_unknown(
    warehouse, scenario: str, implausible: bool
) -> None:
    """M6: 0 mg sodium on instant noodles is a data error, never a 'lowest sodium' winner."""
    row = gold(warehouse, scenario)
    assert row["category"] in ("Noodles", "Butter", "Other")  # idiyappam: Other, no floor
    assert ("implausible_low_sodium" in row["dq_warnings"]) is implausible
    assert ("high_sodium" in row["unknown_flags"]) is implausible
    assert row["sodium_mg_100g"] is not None  # the label value is still published as-is
    if scenario == "noodles_salty":
        assert "high_sodium" in row["red_flags"]


def test_pack_sizes_of_one_product_share_a_family(warehouse) -> None:
    small, large = gold(warehouse, "pack_100g"), gold(warehouse, "pack_500g")
    assert small["family_id"] == large["family_id"] == min(small["code"], large["code"])
    # 3, not 2: the newer "Premium Table Butter" label version joins too (and is the one ranked)
    assert small["family_size"] == large["family_size"] == 3


def test_newest_label_version_is_the_one_ranked(warehouse) -> None:
    """User call (M6): same brand + same name + same shelf = one product, whatever the label
    says; the newest label is ranked (Milky Mist High Protein Paneer: 2026 label, not 2025)."""
    rows = [gold(warehouse, s) for s in ("pack_100g", "pack_500g", "pack_new_recipe")]
    assert len({r["family_id"] for r in rows}) == 1
    assert {r["family_size"] for r in rows} == {3}
    assert [r["is_family_rep"] for r in rows] == [False, False, True]


def test_same_label_slightly_different_name_is_one_product(warehouse) -> None:
    """User report: Kissan "fruit jam" (sat fat N/A) and "kissan mixed fruit jam" (sat fat 0 g)
    showed as two products. A value missing on one label is no conflict, the brand word in a
    name doesn't count, and "fruit jam" sits inside "mixed fruit jam" with one word more."""
    a, b = gold(warehouse, "jam_short"), gold(warehouse, "jam_long")
    assert a["family_id"] == b["family_id"] and a["family_size"] == 2


def test_multipack_count_in_a_name_is_not_part_of_the_name(warehouse) -> None:
    """User report: "Marie gold" and "Marie gold 5*117g (4)" (another label) showed twice."""
    assert (
        gold(warehouse, "marie_plain")["family_id"]
        == gold(warehouse, "marie_multipack")["family_id"]
    )


def test_brand_spelling_does_not_split_a_product(warehouse) -> None:
    """User report: "Super You" and "Superyou", same product and label, ranked twice."""
    a, b = gold(warehouse, "brand_spaced"), gold(warehouse, "brand_joined")
    assert a["family_id"] == b["family_id"] and a["family_size"] == 2


def test_same_barcode_owner_needs_a_lookalike_brand(warehouse) -> None:
    """A shared barcode prefix links a product whose brand OFF lost, but never two different
    brands of one owner (Snickers and Bounty Miniatures: same label numbers, same "miniatures")."""
    assert (
        gold(warehouse, "brand_missing")["family_id"]
        == gold(warehouse, "brand_present")["family_id"]
    )
    assert (
        gold(warehouse, "owner_snickers")["family_id"]
        != gold(warehouse, "owner_bounty")["family_id"]
    )


def test_rounding_and_lookalike_brands_do_not_split_a_product(warehouse) -> None:
    """User report: three AS-IT-IS soy isolates ranked apart (377.14 vs 377 kcal; brands "Asitis"
    and "AS-IT-IS ONE" on one barcode company prefix)."""
    a, b = gold(warehouse, "round_typed"), gold(warehouse, "round_rounded")
    assert a["family_id"] == b["family_id"] and a["family_size"] == 2


@pytest.mark.parametrize(
    ("x", "y"), [("words_apart", "words_joined"), ("size_glued", "size_apart")]
)
def test_name_spacing_does_not_split_a_product(warehouse, x: str, y: str) -> None:
    """ "Pro Biotic" = "Probiotic", "Malai Kulfi125ml" = "Malai Kulfi"."""
    a, b = gold(warehouse, x), gold(warehouse, y)
    assert a["family_id"] == b["family_id"] and a["family_size"] == 2


@pytest.mark.parametrize(
    ("scenario", "shelf"),
    [
        ("nameless_tagged", "Other"),  # nobody can tell what it is from a leaderboard row
        ("ice_cream_soda", "Soft Drinks"),
        ("paneer_soda", "Soft Drinks"),
        ("ice_candy", "Ice Cream & Frozen Desserts"),
        ("rusk_tagged_bread", "Rusks"),  # user call: rusks are their own shelf, whatever OFF tags
        ("choco_pie", "Cakes & Bakery"),
        ("taka_tak_tagged_puffs", "Chips & Nachos"),  # user call
        ("cheese_momo", "Ready-to-Eat & Instant Mixes"),
        ("cake_rusk", "Rusks"),
        ("milk_toast", "Rusks"),  # Indian "toast" is a rusk
        ("toast_cereal", "Breakfast Cereals"),
    ],
)
def test_top_20_audit_classes(warehouse, scenario: str, shelf: str) -> None:
    """Classes the top-20 audit found misshelved (10 Dec 2026), fixed by rule, not per barcode."""
    assert gold(warehouse, scenario)["category"] == shelf


def test_brand_only_name_links_on_an_identical_label(warehouse) -> None:
    """ "Sprite" / "SPRITE" with one label: the same product. (A brand-only name still never
    links through the looser label-version rule: "Maggi" names many products.)"""
    a, b = gold(warehouse, "bare_name_a"), gold(warehouse, "bare_name_b")
    assert a["family_id"] == b["family_id"]


def test_one_word_name_never_absorbs_a_variant(warehouse) -> None:
    """Brand stripped, "Parle-G" is just {g}: it must not swallow "Parle-G Gold", a different
    biscuit, even with a copied label."""
    assert (
        gold(warehouse, "biscuit_g")["family_id"] != gold(warehouse, "biscuit_g_gold")["family_id"]
    )


def test_sparse_labels_join_only_by_name(warehouse) -> None:
    a, b = gold(warehouse, "pack_sparse_a"), gold(warehouse, "pack_sparse_b")
    assert a["family_id"] == b["family_id"]  # "Plain Butter" 100 g and 200 g: same name


@pytest.mark.parametrize(
    "scenario",
    [
        "pack_lookalike",  # same brand and nutrition, different name: copied label
        "brand_only_a",  # name is only the brand: can't tell which product
        "brand_only_b",
    ],
)
def test_lookalikes_never_join_a_family(warehouse, scenario: str) -> None:
    row = gold(warehouse, scenario)
    assert (row["family_id"], row["family_size"], row["is_family_rep"]) == (row["code"], 1, True)


def test_a_generic_name_never_merges_two_recipes(warehouse) -> None:
    """Review finding: Milky Mist "Paneer" (16 g protein, 22 g fat) and Milky Mist "Paneer"
    (25 g protein, 7 g fat) share a name, but the energy shares say two recipes: the newer
    high-protein label must not stand for, and hide, the regular paneer."""
    a, b = gold(warehouse, "paneer_regular"), gold(warehouse, "paneer_high_protein")
    assert a["family_id"] != b["family_id"]
    assert a["is_family_rep"] and b["is_family_rep"]


def test_a_per_serving_copy_is_a_version_but_never_the_representative(warehouse) -> None:
    """Same recipe typed per serving: every value shrinks alike, so it joins the family, but
    at a quarter of the energy it can't represent it, even though it is the newest label."""
    full, small = gold(warehouse, "kulfi_full"), gold(warehouse, "kulfi_per_serving")
    assert full["family_id"] == small["family_id"]
    assert full["is_family_rep"] and not small["is_family_rep"]


def test_nameless_products_never_join_a_family(warehouse) -> None:
    """Review finding: silver shows a missing name as 'Unnamed product', which linked every
    nameless Britannia biscuit into one family and hid the others from search."""
    for s in ("unnamed_biscuit_a", "unnamed_biscuit_b"):
        row = gold(warehouse, s)
        assert row["name"] == "Unnamed product"
        assert (row["family_id"], row["family_size"]) == (row["code"], 1)


def test_soft_drink_sugar_is_checked_against_its_carbs(warehouse) -> None:
    """Regular cola labelled 0 g sugar with 10.6 g carbs is a label error (in a drink the carbs
    are the sugar); a diet cola with no carbs, and a maltodextrin gel by name, are not."""
    cola = gold(warehouse, "cola_regular_zero_sugar")
    assert cola["category"] == "Soft Drinks"
    assert "implausible_low_sugar" in cola["dq_warnings"] and "high_sugar" in cola["unknown_flags"]
    for s in ("cola_diet", "energy_gel"):
        row = gold(warehouse, s)
        assert row["category"] == "Soft Drinks"
        assert "implausible_low_sugar" not in row["dq_warnings"]


def test_protein_cap_reroute_is_recorded(warehouse) -> None:
    row = warehouse.sql(
        "SELECT rerouted_above_protein_cap FROM gold.gold_product_categories WHERE code = ?",
        params=[IDS["whey_named_by_flavour"]],
    ).fetchall()
    assert row == [(True,)]


def test_manual_override_is_final_and_labelled(warehouse) -> None:
    """category_overrides.csv: a reviewed per-barcode fix beats tags, rules and caps."""
    override = "8902080365043"  # Mountain Dew, tagged en:cheeses on OFF
    row = warehouse.sql(
        "SELECT category, category_source FROM gold.gold_products WHERE code = ?", params=[override]
    ).fetchall()
    assert row == [("Soft Drinks", "manual")]


def shelf(wh: duckdb.DuckDBPyConnection, barcode: str) -> tuple[str, str]:
    rows = wh.sql(
        "SELECT category, category_source FROM gold.gold_products WHERE code = ?", params=[barcode]
    ).fetchall()
    assert len(rows) == 1, barcode
    return rows[0]


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        # no tag or rule places it: the LLM's shelf, labelled as such
        ("llm_shelved", ("Namkeen", "llm")),
        # OFF renamed the product since it was labelled: the label no longer applies
        ("llm_renamed", ("Other", "none")),
        # same name and brand, edited ingredients: the LLM never saw this evidence
        ("llm_ingredients_changed", ("Other", "none")),
        # OFF tagged it since: a tag beats an LLM label
        ("llm_tag_wins", ("Biscuits", "off_tag")),
        # the 'cola' rule's liquid pick fails the kcal cap; the LLM's SOLID shelf may place it
        ("llm_after_liquid_cap", ("Sweets", "llm")),
        # a LIQUID LLM pick can't rescue a 463 kcal "energy drink": still a data error
        ("llm_liquid_blocked", ("Other", "none")),
    ],
)
def test_llm_shelf_label(warehouse, scenario: str, expected: tuple[str, str]) -> None:
    assert shelf(warehouse, BARCODE_ROWS[scenario][0]) == expected


def test_llm_scenarios_have_a_seed_row() -> None:
    """The 'falls back' scenarios only prove something if a label exists for the code."""
    with (ROOT / "transform" / "seeds" / "llm_category_labels.csv").open() as f:
        seeded = {r["code"]: r["category"] for r in csv.DictReader(f)}
    for scenario in (
        "llm_renamed",
        "llm_ingredients_changed",
        "llm_tag_wins",
        "llm_liquid_blocked",
    ):
        assert seeded.get(BARCODE_ROWS[scenario][0], "Other") != "Other", scenario


@pytest.mark.parametrize("scenario", ["llm_after_liquid_cap", "llm_liquid_blocked"])
def test_llm_cap_reroute_is_still_flagged(warehouse, scenario: str) -> None:
    """An LLM label that rescues a cap reroute doesn't hide the data warning."""
    (warnings, rerouted) = warehouse.sql(
        "SELECT g.dq_warnings, c.rerouted_above_liquid_cap FROM gold.gold_products AS g "
        "JOIN gold.gold_product_categories AS c USING (code) WHERE g.code = ?",
        params=[BARCODE_ROWS[scenario][0]],
    ).fetchall()[0]
    assert "liquid_kcal_above_cap" in warnings and rerouted


def test_too_little_energy_for_the_shelf_makes_the_whole_label_untrusted(warehouse) -> None:
    """User report: ghee at 5 g fat / 45 kcal "per 100 g" is a per-serving label. Nothing is
    rescaled; the label is flagged and every nutrient check becomes unverified."""
    ghee = gold(warehouse, "ghee_per_serving")
    assert ghee["category"] == "Ghee"
    assert "implausible_energy_density" in ghee["dq_warnings"]
    assert ghee["fat_100g"] == 5  # published as labelled, never rescaled
    for flag in ("high_sugar", "high_sodium", "high_sat_fat", "contains_trans_fat"):
        assert flag in ghee["unknown_flags"] and flag not in ghee["red_flags"]
    assert "implausible_energy_density" in gold(warehouse, "biscuit_mixed_label")["dq_warnings"]
    assert "implausible_energy_density" not in gold(warehouse, "basil_seeds_real")["dq_warnings"]
    assert "implausible_energy_density" not in gold(warehouse, "shirataki_noodles")["dq_warnings"]


@pytest.mark.parametrize("scenario", ["juice_4_kcal", "juice_unknown_fat"])
def test_more_energy_in_the_macros_than_on_the_label(warehouse, scenario: str) -> None:
    """A juice at 4 kcal with 12.2 g carbs (49 kcal) topped "fewest calories" on Juices."""
    juice = gold(warehouse, scenario)
    assert juice["category"] == "Juices"
    # the first warning keeps it off every leaderboard, the second says why
    assert {"implausible_energy_density", "macros_exceed_energy"} <= set(juice["dq_warnings"])
    assert juice["kcal_100g"] == 4  # published as labelled, never corrected
    for flag in ("high_sugar", "high_sodium", "high_sat_fat", "contains_trans_fat"):
        assert flag in juice["unknown_flags"] and flag not in juice["red_flags"]


@pytest.mark.parametrize("scenario", ["jam_sorbitol", "high_fibre_snack", "bread_at_energy_limit"])
def test_labels_whose_low_energy_has_an_explanation(warehouse, scenario: str) -> None:
    warnings = gold(warehouse, scenario)["dq_warnings"]
    assert "macros_exceed_energy" not in warnings and "implausible_energy_density" not in warnings


def test_an_all_zero_sauce_label_is_untrusted(warehouse) -> None:
    sauce = gold(warehouse, "soy_sauce_all_zero")
    assert sauce["category"] == "Soy & Chilli Sauces"
    assert "implausible_energy_density" in sauce["dq_warnings"]
    assert "macros_exceed_energy" not in sauce["dq_warnings"]


@pytest.mark.parametrize(
    ("scenario", "category", "implausible"),
    [
        ("milk_zero_sodium", "Milk", True),  # milk naturally has ~40-50 mg per 100 ml
        ("curd_sodium_unit_slip", "Curd", True),
        ("milk_at_sodium_floor", "Milk", False),  # exactly 5 mg is kept (strict <)
        ("ghee_zero_sodium", "Ghee", False),  # pure fat really is ~0 mg
    ],
)
def test_dairy_with_no_sodium_is_unknown_not_low(
    warehouse, scenario: str, category: str, implausible: bool
) -> None:
    row = gold(warehouse, scenario)
    assert row["category"] == category
    assert ("implausible_low_sodium" in row["dq_warnings"]) is implausible
    assert ("high_sodium" in row["unknown_flags"]) is implausible
    assert "implausible_energy_density" not in row["dq_warnings"]  # still ranked on calories


def test_sodium_above_the_shelf_ceiling_is_unknown_not_high(warehouse) -> None:
    slip, real = gold(warehouse, "curd_unit_slip"), gold(warehouse, "masala_oats_real")
    assert slip["sodium_mg_100g"] == 50_000  # published as labelled...
    assert "implausible_high_sodium" in slip["dq_warnings"]  # ...but untrusted:
    assert "high_sodium" in slip["unknown_flags"] and "high_sodium" not in slip["red_flags"]
    assert "implausible_high_sodium" not in real["dq_warnings"]  # 2,400 mg masala oats is real
    assert "high_sodium" in real["red_flags"]


def test_fat_cap_reroute_is_recorded(warehouse) -> None:
    rows = dict(
        warehouse.sql(
            "SELECT code, rerouted_above_fat_cap FROM gold.gold_product_categories"
            " WHERE code IN (?, ?)",
            params=[IDS["fried_moong_dal"], IDS["raw_moong_dal"]],
        ).fetchall()
    )
    assert rows == {IDS["fried_moong_dal"]: True, IDS["raw_moong_dal"]: False}


def test_liquid_cap_reroute_is_flagged(warehouse) -> None:
    assert "liquid_kcal_above_cap" in gold(warehouse, "liquid_cap_to_other")["dq_warnings"]
    assert "liquid_kcal_above_cap" not in gold(warehouse, "form_redirect")["dq_warnings"]


def test_row_hash_changes_only_with_content(warehouse) -> None:
    a, b = gold(warehouse, "palm_free"), gold(warehouse, "palm_maybe")
    assert a["row_hash"] != b["row_hash"] and len(a["row_hash"]) == 32


# ----- M3 review findings


def test_impossible_sodium_is_quarantined(warehouse) -> None:
    assert rejected(warehouse)["sodium_impossible"] == "macro_out_of_range"


def test_non_finite_number_is_unknown_not_a_crash(warehouse) -> None:
    row = gold(warehouse, "nan_sugar")
    assert row["sugars_100g"] is None and "high_sugar" in row["unknown_flags"]


def test_valid_duplicate_beats_a_newer_broken_one(warehouse) -> None:
    rows = warehouse.sql(
        "SELECT name FROM gold.gold_products WHERE code = '8900000009978'"
    ).fetchall()
    assert rows == [("CleanOld",)]
    assert rejected(warehouse)["BrokenNew"] == "duplicate_code"


@pytest.mark.parametrize("scenario", ["sugar_at_solid_threshold", "sugar_at_liquid_threshold"])
def test_thresholds_are_strictly_greater_than(warehouse, scenario: str) -> None:
    assert "high_sugar" not in gold(warehouse, scenario)["red_flags"]


@pytest.mark.parametrize("scenario", ["kcal_at_cap", "protein_at_boundary"])
def test_hard_rule_boundaries_are_kept(warehouse, scenario: str) -> None:
    assert gold(warehouse, scenario)["is_incomplete"] is False


def test_fibre_badge_boundaries(warehouse) -> None:
    assert gold(warehouse, "fibre_at_6")["good_flags"] == ["high_fibre"]
    assert gold(warehouse, "fibre_at_3")["good_flags"] == ["source_of_fibre"]


def test_fat_and_fibre_warnings(warehouse) -> None:
    assert "sat_fat_exceeds_fat" in gold(warehouse, "sat_fat_over_fat")["dq_warnings"]
    assert "fiber_exceeds_carbs" in gold(warehouse, "fibre_over_carbs")["dq_warnings"]
