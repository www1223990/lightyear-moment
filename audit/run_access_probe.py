#!/usr/bin/env python3
"""Small anonymous HTTP availability probe for the phase-5 audit (no auth bypass)."""
import csv, json, time, urllib.request, urllib.error
from datetime import datetime, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
OUT = Path(__file__).resolve().parent
ENDPOINTS = [
    ("NMDB_REALTIME", "https://www.nmdb.eu/rt/realtime.txt", "GET"),
    ("NMDB_NEST", "https://www.nmdb.eu/nest/", "GET"),
    ("SWPC_GOES18_PRIMARY_1DAY", "https://services.swpc.noaa.gov/json/goes/primary/xrays-1-day.json", "GET"),
    ("SWPC_GOES19_SECONDARY_1DAY", "https://services.swpc.noaa.gov/json/goes/secondary/xrays-1-day.json", "GET"),
    ("SWPC_PRODUCT_PAGE", "https://www.swpc.noaa.gov/products/goes-x-ray-flux", "GET"),
    ("NCEI_PRODUCT_PAGE", "https://www.ncei.noaa.gov/products/goes-r-extreme-ultraviolet-xray-irradiance", "GET"),
    ("NCEI_L2_1S_GOES18_DIR", "https://data.ngdc.noaa.gov/platforms/solar-space-observing-satellites/goes/goes18/l2/data/xrsf-l2-flx1s_science/", "GET"),
    ("NCEI_L2_1S_GOES19_DIR", "https://data.ngdc.noaa.gov/platforms/solar-space-observing-satellites/goes/goes19/l2/data/xrsf-l2-flx1s_science/", "GET"),
    ("SPOT_GOES18_EXIS_PRODUCTS", "https://www.ncei.noaa.gov/cloud-access/space-weather-portal/api/v1/products?sat=GOES-18&inst=EXIS", "GET"),
    ("SPOT_GOES19_EXIS_PRODUCTS", "https://www.ncei.noaa.gov/cloud-access/space-weather-portal/api/v1/products?sat=GOES-19&inst=EXIS", "GET"),
    ("NOAA_S3_GOES18_EXIS_L2_XRSF", "https://noaa-goes18.s3.amazonaws.com/?list-type=2&prefix=EXIS-L2-XRSF/&max-keys=20", "GET"),
    ("NOAA_S3_GOES19_EXIS_L2_XRSF", "https://noaa-goes19.s3.amazonaws.com/?list-type=2&prefix=EXIS-L2-XRSF/&max-keys=20", "GET"),
    ("ICECUBE_PUBLICDATA_INDEX", "https://icecube.umd.edu/PublicData/", "GET"),
    ("ICECUBE_ODF_LARGENCH_HEAD", "https://icecube.umd.edu/PublicData/data/LargeNChSample_122252.odf.gz", "HEAD"),
    ("ICECUBE_SNDAQ_ALARM_LIST_HEAD", "https://user-web.icecube.wisc.edu/~hitspool/alarm_list.txt", "HEAD"),
    ("ICECUBE_SNDAQ_SN_INDEX", "https://user-web.icecube.wisc.edu/~hitspool/sndaq_sn/", "GET"),
    ("ICECUBE_CONVEY_ROOT", "https://convey.icecube.wisc.edu/", "GET"),
    ("ICECUBE_SNDAQ_2MS_DATASETS", "https://convey.icecube.wisc.edu/data/ana/Supernova/sn2ms/main/sn2ms_dropdown_datasets.html", "GET"),
    ("ICECUBE_HITSPOOL_DATASETS", "https://convey.icecube.wisc.edu/data/ana/Supernova/Hitspool/Summaries/sn_dropdown_datasets.html", "GET"),
    ("ICECUBE_HITSPOOL_SNALERT_HITTABLES", "https://convey.icecube.wisc.edu/data/ana/Supernova/Hitspool/SNALERT_20140816_160759/HitTables/", "GET"),
    ("ICECUBE_HITSPOOL_1MS_SCALERS", "https://convey.icecube.wisc.edu/data/ana/Supernova/Hitspool/SNALERT_20140816_160759/HitTables/SNALERT_20140816_160759_hitspool_subthreshold_1msSCALERS.txt", "GET"),
    ("ICECUBE_LIVE_HITSPOOL", "https://live.icecube.wisc.edu/hitspool/", "GET"),
    ("ICECUBE_ATWD_MANUAL", "https://docushare.icecube.wisc.edu/dsweb/Get/Document-21613/atwd_manual.pdf", "GET"),
    ("ICECUBE_DATA_RELEASES", "https://icecube.wisc.edu/science/data-releases/", "GET"),
    ("ICECUBE_HESE_12YR_PAGE", "https://icecube.wisc.edu/data-releases/2023/07/icecube-hese-12-year-data-release/", "GET"),
    ("ICECUBE_ICECAT1_PAGE", "https://icecube.wisc.edu/data-releases/2023/04/icecat-1-the-icecube-event-catalog-of-alert-tracks/", "GET"),
    ("ICECUBE_ICETRACKS_DR2_PAGE", "https://icecube.wisc.edu/data-releases/2026/05/icecube-second-track-data-release-icetracks-dr2-data-from-2008-2022-for-neutrino-source-searches/", "GET"),
    ("ICECUBE_ICETRACKS_DR2_DATAVERSE", "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/MMIIZA", "GET"),
    ("GCN_ICECUBE_PAGE", "https://gcn.nasa.gov/missions/icecube", "GET"),
    ("PARKES_DAP_J0437", "https://data.csiro.au/collection/csiro:77994", "GET"),
    ("PARKES_DAP_J1022", "https://data.csiro.au/collection/csiro:77994", "GET"),
    ("PTD_II_CSIRO_DAP", "https://data.csiro.au/collection/csiro:65622", "GET"),
    ("PTD_II_GITHUB", "https://github.com/Astroyx/Pulsar_collection", "GET"),
]
def probe(name, url, method):
    t0=time.time(); rec={"name":name,"url":url,"method":method,"checked_utc":datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    try:
        req=urllib.request.Request(url, method=method, headers={"User-Agent":"Mozilla/5.0 (compatible; public-audit; no-auth)"})
        with urllib.request.urlopen(req, timeout=25) as r:
            body=b"" if method=="HEAD" else r.read(1500000)
            rec.update(final_url=r.geturl(), http_status=r.status, content_type=r.headers.get("Content-Type",""),
                       bytes_read=len(body), www_authenticate=r.headers.get("WWW-Authenticate",""),
                       body_excerpt=body[:220].decode("utf-8","replace").replace("\n"," "))
    except urllib.error.HTTPError as e:
        body=e.read(20000)
        rec.update(final_url=e.geturl(), http_status=e.code, content_type=e.headers.get("Content-Type",""),
                   bytes_read=len(body), www_authenticate=e.headers.get("WWW-Authenticate",""),
                   body_excerpt=body[:220].decode("utf-8","replace").replace("\n"," "))
    except Exception as e:
        rec.update(final_url="", http_status=-1, error=f"{type(e).__name__}: {e}")
    rec["latency_s"]=round(time.time()-t0,3)
    return rec
rows=[probe(*x) for x in ENDPOINTS]
cols=list(dict.fromkeys(k for r in rows for k in r))
with (OUT/"access_probe_current.csv").open("w",newline="",encoding="utf-8") as f:
    w=csv.DictWriter(f,fieldnames=cols); w.writeheader(); w.writerows(rows)
(OUT/"access_probe_current.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
for r in rows:
    print(f"{r['name']:<38} {r['http_status']:>4} {str(r.get('final_url',''))[:70]}")
