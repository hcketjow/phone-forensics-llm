import os
from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import networkx
import numpy
from sklearn.cluster import DBSCAN

from geo import device_zone, haversine_km
from gui import analysis

CLUSTER_RADIUS_KM = 0.15
SHARED_RADIUS_KM = 0.3
RELIABILITY_RANK = {"wysoka": 0, "średnia": 1, "niska": 2}
DAYPARTS = (("noc", 0, 6), ("rano", 6, 12), ("popołudnie", 12, 18), ("wieczór", 18, 24))
MAX_CONTACTS_PER_PHONE = 60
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


def contact_network(phones):
    ready = [phone for phone in phones if phone.get("db_path") and os.path.exists(phone["db_path"])]
    graph = networkx.Graph()
    per_phone = {}
    for phone in ready:
        node = f"p{phone['id']}"
        graph.add_node(node, label=phone["name"], kind="phone", relation=phone.get("relation_label"))
        ids = analysis.identifiers(phone["db_path"])
        weights = {key: info["messages"] + 3 * info["calls"] + (1 if info["contact"] else 0) for key, info in ids.items()}
        per_phone[phone["id"]] = (ids, weights)
    seen_in = Counter(key for ids, _ in per_phone.values() for key in ids)
    for phone in ready:
        ids, weights = per_phone[phone["id"]]
        top = sorted(weights, key=lambda key: -weights[key])[:MAX_CONTACTS_PER_PHONE]
        keep = set(top) | {key for key in ids if seen_in[key] > 1}
        for key in keep:
            info = ids[key]
            node = f"c{key}"
            label = sorted(info["labels"])[0] if info["labels"] else f"…{key}"
            if node not in graph:
                graph.add_node(node, label=label, kind="contact", key=key, phones=seen_in[key])
            graph.add_edge(f"p{phone['id']}", node, weight=max(1, weights[key]),
                           messages=info["messages"], calls=info["calls"], in_contacts=info["contact"])
    communities = (networkx.algorithms.community.louvain_communities(graph, weight="weight", seed=1)
                   if graph.number_of_edges() else [set(graph.nodes)])
    group = {node: group_index for group_index, members in enumerate(communities) for node in members}
    return {
        "nodes": [{"id": node, **attributes, "group": group.get(node, 0), "degree": graph.degree(node, weight="weight")}
                  for node, attributes in graph.nodes(data=True)],
        "edges": [{"source": source, "target": target, **attributes} for source, target, attributes in graph.edges(data=True)],
        "groups": len(communities),
    }
