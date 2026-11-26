import argparse
import sqlite3

from geo import device_zone, plausible_point

ORIGINAL_SOURCE = "GPS HAL - MediaTek last known fix (data/vendor/gps/mtkgps.dat), bez znacznika czasu"


def fix(database_path):
    db = sqlite3.connect(database_path)
    reference = device_zone(db)
    print(f"  strefa urządzenia: {reference or 'nie znaleziono – zostaje tylko bliskość innych pozycji'}")
    evidence = [(latitude, longitude) for latitude, longitude in db.execute(
        "SELECT latitude, longitude FROM locations WHERE latitude IS NOT NULL AND source NOT LIKE 'GPS HAL%' "
        "AND reliability IN ('fizyczna', 'aktywność użytkownika')")]
    kept = rejected = 0
    for rowid, latitude, longitude in db.execute(
            "SELECT rowid, latitude, longitude FROM locations WHERE source = ?", (ORIGINAL_SOURCE,)).fetchall():
        plausible, why = plausible_point(latitude, longitude, reference, evidence)
        if plausible:
            db.execute("UPDATE locations SET source = source || '; ' || ? WHERE rowid = ?", (why, rowid))
            kept += 1
        else:
            db.execute("UPDATE locations SET source = source || '; ' || ?, reliability = 'szum dekodera', "
                       "place = 'odrzucone trafienie dekodera' WHERE rowid = ?", (why, rowid))
            rejected += 1
    db.commit()
    db.close()
    print(f"  wiarygodne: {kept}, oznaczone jako szum dekodera: {rejected}")
    return kept, rejected


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("db", help="baza data.db do naprawy (zmieniana w miejscu – zrób kopię)")
    fix(parser.parse_args().db)


if __name__ == "__main__":
    main()
