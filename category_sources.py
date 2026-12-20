"""Which Wikipedia categories feed each fact category.

Edit this file to change category sources. generate_rewrites.py imports
CATEGORY_SOURCES from here. The allowed category names live in categories.py,
and this file is checked against them at import time.

Each allowed category maps to the Wikipedia categories that place an article in it.
An article is in a category if it sits directly in one of these. Used by
assign-categories (no Gemini requests) and by `generate --fact-category` with no
source flag. An empty list means the category can only come from a titles file.
These names are starting points: check the dry-run output before using --write.
"""

CATEGORY_SOURCES = {
    "animals": ["Category:Animals", "Category:Mammals", "Category:Birds", "Category:Fish",
                "Category:Reptiles", "Category:Amphibians", "Category:Insects"],
    "european-capitals": ["Category:Capital cities in Europe"],
    "us-cities": ["Category:Cities in the United States"],
    "us-states": ["Category:States of the United States"],
    "european-monarchs": ["Category:English monarchs", "Category:French monarchs",
                          "Category:Spanish monarchs", "Category:Monarchs of the United Kingdom",
                          "Category:Monarchs of Great Britain"],
    "history": ["Category:Communist states"],
    "european-history": ["Category:Early modern history of France", "Category:Modern history of France",
                         "Category:United Kingdom in World War I", "Category:United Kingdom in World War II",
                         "Category:Roman Empire", "Category:British Empire", "Category:Russian Empire",
                         "Category:Austria-Hungary", "Category:German Empire", 
                         "Category:Former monarchies of Europe",
                         "Category:Wars involving the Habsburg monarchy",
                         "Category:Wars involving the Holy Roman Empire"],
    "american-history": ["Category:United States in World War I", "Category:United States in World War II",
                         "Category:Aftermath of World War II in the United States", 
                         "Category:Founding Fathers of the United States"],
    "popes": ["Category:Popes"],
    "roman-emperors": ["Category:Roman emperors"],
    "fruits": ["Category:Fruit", "Category:Edible fruits"],
    "vegetables": ["Category:Vegetables"],
    "astronomy": ["Category:Planets of the Solar System", "Category:Moons"],
    "chemistry": ["Category:Chemical elements"],
    "geography": ["Category:Rivers of the United States", "Category:Seven Summits",
                  "Category:Oceans"],
    "sports": ["Category:Olympic Games", "Category:Olympic Games by host country",
               "Category:NFL teams", "Category:NBA teams", "Category:Major League Baseball teams",
               "Category:Pro Football Hall of Fame inductees", "Category:National Baseball Hall of Fame inductees",
               "Category:Naismith Memorial Basketball Hall of Fame inductees"],
    # Category:College Football Hall of Fame inductees has 1193 articles; this is too many
    "languages": ["Category:Lingua francas"],
    "actors": [],
    # Tier 1 (agreed Dec 20): Egypt uses direct subcategories only; add --subcategories for depth.
    "ancient-egypt": ["Category:Old Kingdom of Egypt", "Category:Middle Kingdom of Egypt",
                      "Category:New Kingdom of Egypt"],
    "cold-war": ["Category:Cold War"],
    "urban-forests": ["Category:Urban forests in the United States"],
    "world-history": ["Category:Former transcontinental empires"],
}

# maybe 
# https://en.wikipedia.org/wiki/Category:Former_monarchies_of_North_America
# https://en.wikipedia.org/wiki/Category:Medieval_history_of_Italy
# https://en.wikipedia.org/wiki/Category:Modern_history_of_Italy
# https://en.wikipedia.org/wiki/Category:Autocracy