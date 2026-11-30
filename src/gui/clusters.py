import os
import re
from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy
from sklearn.cluster import DBSCAN

from geo import device_zone, haversine_km
from gui import analysis, owners

CLUSTER_RADIUS_KM = 0.15
SHARED_RADIUS_KM = 0.3
RELIABILITY_RANK = {"wysoka": 0, "średnia": 1, "niska": 2}
DAYPARTS = (("noc", 0, 6), ("rano", 6, 12), ("popołudnie", 12, 18), ("wieczór", 18, 24))
GENERIC_NAMES = {"twoja lokalizacja", "your location", "moja lokalizacja", "ostatnia znana pozycja gps (last known fix)",
                 "pozycja", "odrzucone trafienie dekodera"}


def phone_zone(db_path):
    with analysis.open_ro(db_path) as db:
        try:
            reference = device_zone(db) if analysis.has_table(db, "files") else None
        except Exception:
            reference = None
    try:
        return ZoneInfo(reference["zone"]) if reference else timezone.utc
    except ZoneInfoNotFoundError:
        return timezone.utc


def to_local(time_utc, zone):
    try:
        return datetime.strptime(time_utc[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).astimezone(zone)
    except (TypeError, ValueError):
        return None


def location_clusters(db_path):
    points = [point for point in analysis.locations(db_path) if point.get("latitude") is not None]
    if not points:
        return {"zone": None, "clusters": []}
    zone = phone_zone(db_path)
    coords = numpy.radians([[point["latitude"], point["longitude"]] for point in points])
    labels = DBSCAN(eps=CLUSTER_RADIUS_KM / 6371.0, min_samples=1, metric="haversine",
                    algorithm="ball_tree").fit_predict(coords)
    clusters = []
    for label in sorted(set(labels)):
        members = [point for point, point_label in zip(points, labels) if point_label == label]
        local = [local_time for local_time in (to_local(point["time_utc"], zone) for point in members if point.get("time_utc")) if local_time]
        names = Counter(name for name in ((point.get("place") or point.get("address")) for point in members)
                        if name and name.strip().casefold() not in GENERIC_NAMES)
        kinds = Counter(name for name in (point.get("place") for point in members) if name and name.strip().casefold() in GENERIC_NAMES)
        dayparts = Counter(next(name for name, start_hour, end_hour in DAYPARTS if start_hour <= local_time.hour < end_hour) for local_time in local)
        best = min((point.get("reliability") for point in members), key=lambda reliability: RELIABILITY_RANK.get(reliability, 3))
        times = sorted(point["time_utc"] for point in members if point.get("time_utc"))
        clusters.append({
            "latitude": round(float(numpy.mean([point["latitude"] for point in members])), 6),
            "longitude": round(float(numpy.mean([point["longitude"] for point in members])), 6),
            "name": names.most_common(1)[0][0] if names else None,
            "names": [name for name, _ in names.most_common(4)],
            "generic": kinds.most_common(1)[0][0] if kinds else None,
            "count": len(members),
            "with_time": len(local),
            "days": len({local_time.date() for local_time in local}),
            "dates": sorted({local_time.date().isoformat() for local_time in local}),
            "first_utc": times[0] if times else None,
            "last_utc": times[-1] if times else None,
            "dayparts": {name: dayparts.get(name, 0) for name, _, _ in DAYPARTS},
            "reliability": best,
            "sources": [source for source, _ in Counter(point.get("found_by") for point in members).most_common()],
        })
    clusters.sort(key=lambda cluster: (RELIABILITY_RANK.get(cluster["reliability"], 3), -cluster["count"], -cluster["days"]))
    for number, cluster in enumerate(clusters, 1):
        cluster["id"] = number
        cluster["label"] = cluster["name"] or (f"{cluster['generic']} ({cluster['latitude']:.4f}, {cluster['longitude']:.4f})" if cluster.get("generic")
                                   else f"skupisko {number} ({cluster['latitude']:.4f}, {cluster['longitude']:.4f})")
    return {"zone": getattr(zone, "key", "UTC"), "clusters": clusters}


def shared_clusters(phones):
    ready = [phone for phone in phones if phone.get("db_path") and os.path.exists(phone["db_path"])]
    per_phone = {phone["id"]: location_clusters(phone["db_path"])["clusters"] for phone in ready}
    names = {phone["id"]: phone["name"] for phone in ready}
    shared = []
    ids = list(per_phone)
    for index, phone_a in enumerate(ids):
        for phone_b in ids[index + 1:]:
            for cluster_a in per_phone[phone_a]:
                for cluster_b in per_phone[phone_b]:
                    distance = haversine_km(cluster_a["latitude"], cluster_a["longitude"], cluster_b["latitude"], cluster_b["longitude"])
                    if distance <= SHARED_RADIUS_KM:
                        shared.append({"phone_a": names[phone_a], "phone_b": names[phone_b], "cluster_a": cluster_a, "cluster_b": cluster_b,
                                       "distance_km": round(distance, 3),
                                       "common_dates": sorted(set(cluster_a["dates"]) & set(cluster_b["dates"]))})
    shared.sort(key=lambda entry: (-len(entry["common_dates"]), entry["distance_km"]))
    return shared


SERVICE_LABEL = re.compile(r"(?i)obslug|poczta g|voicemail|informacj|roaming|telekonferenc|infolini|doladow|serwis|"
                           r"operator|customer|biuro|centrum|pomoc|support|alert|rcb|^(play|plus|orange|t-mobile|heyah|virgin)\b")
DIRECT_WINDOW_S = 600
GENERIC_CONTACT_LABEL = re.compile(r"(?i)^(komorka|telefon|mobile|cell|dom|home|praca|work|inny|other|glowny|main|faks|fax)$")
MIN_DIRECT_TEXT = 6


def service_identifier(info):
    return any(SERVICE_LABEL.search(analysis.strip_pl(label)) for label in info["labels"])


def message_rows(db_path):
    with analysis.open_ro(db_path) as db:
        if not analysis.has_table(db, "messages"):
            return []
        return db.execute("SELECT time_utc, direction, contact, body FROM messages WHERE body IS NOT NULL").fetchall()


def seconds(time_utc):
    try:
        return datetime.strptime(str(time_utc)[:19], "%Y-%m-%d %H:%M:%S").timestamp()
    except (TypeError, ValueError):
        return None


def direct_links(phones):
    found = []
    rows = {phone["id"]: message_rows(phone["db_path"]) for phone in phones}
    lids = {phone["id"]: analysis.lid_map(phone["db_path"]) for phone in phones}
    for index, phone_a in enumerate(phones):
        for phone_b in phones[index + 1:]:
            by_text = {}
            for position, (time_utc, direction, contact, body) in enumerate(rows[phone_b["id"]]):
                text = analysis.strip_pl(" ".join(str(body).split()))
                if len(text) >= MIN_DIRECT_TEXT:
                    by_text.setdefault(text, []).append((position, seconds(time_utc), direction, contact))
            matches, numbers_a, numbers_b, used = [], Counter(), Counter(), set()
            for time_utc, direction, contact, body in rows[phone_a["id"]]:
                text, moment = analysis.strip_pl(" ".join(str(body).split())), seconds(time_utc)
                options = [(abs(moment - other_moment), position, other_contact)
                           for position, other_moment, other_direction, other_contact in by_text.get(text, [])
                           if position not in used and moment is not None and other_moment is not None
                           and abs(moment - other_moment) <= DIRECT_WINDOW_S
                           and {direction, other_direction} == {"sent", "received"}]
                if not options:
                    continue
                _, position, other_contact = min(options, key=lambda option: option[:2])
                used.add(position)
                matches.append({"time_utc": time_utc, "text": str(body)[:120], "from": phone_a["name"] if direction == "sent" else phone_b["name"]})
                for counter, value, phone in ((numbers_a, contact, phone_a), (numbers_b, other_contact, phone_b)):
                    key = analysis.number_key(value, lids[phone["id"]])
                    if key:
                        counter[key] += 1
            if matches:
                found.append({"phone_a": phone_a["id"], "phone_b": phone_b["id"], "count": len(matches), "examples": matches[:5],
                              "number_of_b_in_a": numbers_a.most_common(1)[0][0] if numbers_a else None,
                              "number_of_a_in_b": numbers_b.most_common(1)[0][0] if numbers_b else None})
    return found


def contact_network(phones):
    ready = [phone for phone in phones if phone.get("db_path") and os.path.exists(phone["db_path"])]
    direct = direct_links(ready)
    own_numbers, case_lids = {}, {}
    for phone in ready:
        case_lids.update(analysis.lid_map(phone["db_path"]))
        for key in owners.owner_facts(phone)["numbers"]:
            own_numbers[key] = phone["id"]
    for link in direct:
        if link["number_of_b_in_a"]:
            own_numbers[link["number_of_b_in_a"]] = link["phone_b"]
        if link["number_of_a_in_b"]:
            own_numbers[link["number_of_a_in_b"]] = link["phone_a"]
    per_phone, skipped = {}, set()
    for phone in ready:
        ids = analysis.identifiers(phone["db_path"], case_lids)
        kept = {}
        for key, info in ids.items():
            if service_identifier(info):
                skipped.update(info["labels"])
                continue
            if key in own_numbers:
                continue
            kept[key] = info
        per_phone[phone["id"]] = kept
    interacting = {key for kept in per_phone.values() for key, info in kept.items() if info["messages"] or info["calls"]}
    nodes = [{"id": f"p{phone['id']}", "kind": "phone", "label": phone["name"], "relation": phone.get("relation_label"),
              "own_number": next((number for number, owner in own_numbers.items() if owner == phone["id"]), None)}
             for phone in ready]
    edges, contacts = [], {}
    for phone in ready:
        for key, info in per_phone[phone["id"]].items():
            if key not in interacting:
                continue
            contacts.setdefault(key, {"id": f"c{key}", "kind": "contact", "key": key, "labels": set(), "phones": 0,
                                      "interactions": 0})
            contact = contacts[key]
            contact["labels"].update(info["labels"])
            contact["phones"] += 1
            contact["interactions"] += info["messages"] + info["calls"]
            edges.append({"source": f"p{phone['id']}", "target": f"c{key}", "messages": info["messages"], "calls": info["calls"],
                          "in_contacts": info["contact"], "weight": info["messages"] + 3 * info["calls"] + (1 if info["contact"] else 0)})
    for contact in contacts.values():
        names = sorted(label for label in contact.pop("labels") if not GENERIC_CONTACT_LABEL.match(analysis.strip_pl(label.strip())))
        contact["label"] = names[0] if names else f"…{contact['key'][-6:]}"
        contact["names"] = names[:4]
        contact["shared"] = contact["phones"] > 1
        nodes.append(contact)
    for link in direct:
        all_calls = analysis.identifiers(next(phone["db_path"] for phone in ready if phone["id"] == link["phone_a"]))
        link["calls"] = all_calls.get(link["number_of_b_in_a"], {}).get("calls", 0)
        edges.append({"source": f"p{link['phone_a']}", "target": f"p{link['phone_b']}", "direct": True, "messages": link["count"],
                      "calls": link["calls"], "weight": link["count"], "examples": link["examples"]})
    return {"nodes": nodes, "edges": edges, "direct": direct, "skipped_service": sorted(skipped)[:20],
            "shared": sum(1 for contact in contacts.values() if contact["shared"])}
