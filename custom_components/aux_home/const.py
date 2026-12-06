"""Constants for the AUX Home integration."""

from datetime import timedelta

DOMAIN = "aux_home"

CONF_COUNTRY = "country"
CONF_TOKEN = "token"

UPDATE_INTERVAL = timedelta(seconds=60)

# AUX's server routes logins by the account's country (ISO 3166 alpha-3).
# A wrong country can make a correct password look wrong.
COUNTRIES: dict[str, str] = {
    "GBR": "United Kingdom",
    "IRL": "Ireland",
    "NLD": "Netherlands",
    "BEL": "Belgium",
    "DEU": "Germany",
    "FRA": "France",
    "ESP": "Spain",
    "ITA": "Italy",
    "PRT": "Portugal",
    "AUT": "Austria",
    "CHE": "Switzerland",
    "DNK": "Denmark",
    "SWE": "Sweden",
    "NOR": "Norway",
    "FIN": "Finland",
    "POL": "Poland",
    "CZE": "Czechia",
    "SVK": "Slovakia",
    "HUN": "Hungary",
    "ROU": "Romania",
    "BGR": "Bulgaria",
    "GRC": "Greece",
    "HRV": "Croatia",
    "SVN": "Slovenia",
    "LTU": "Lithuania",
    "LVA": "Latvia",
    "EST": "Estonia",
    "LUX": "Luxembourg",
    "MLT": "Malta",
    "CYP": "Cyprus",
    "ISL": "Iceland",
}

# Home Assistant stores the home country as a 2-letter code.
ISO2_TO_ISO3: dict[str, str] = {
    "GB": "GBR", "IE": "IRL", "NL": "NLD", "BE": "BEL", "DE": "DEU", "FR": "FRA",
    "ES": "ESP", "IT": "ITA", "PT": "PRT", "AT": "AUT", "CH": "CHE", "DK": "DNK",
    "SE": "SWE", "NO": "NOR", "FI": "FIN", "PL": "POL", "CZ": "CZE", "SK": "SVK",
    "HU": "HUN", "RO": "ROU", "BG": "BGR", "GR": "GRC", "HR": "HRV", "SI": "SVN",
    "LT": "LTU", "LV": "LVA", "EE": "EST", "LU": "LUX", "MT": "MLT", "CY": "CYP",
    "IS": "ISL",
}
