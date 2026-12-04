"""Optional read-only Google Analytics Data API integration.

No external calls unless both environment variables are configured. Secrets stay
server-side; only aggregate counts are returned to the owner dashboard.
"""
import json
import os
import re
from django.core.cache import cache
from django.utils import timezone


def _rows(report):
    return [[x.get('value', '') for x in row.get('dimensionValues', []) + row.get('metricValues', [])]
            for row in report.get('rows', [])]


def _fetch(property_id, credentials_json, start, end):
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    credentials = service_account.Credentials.from_service_account_info(
        json.loads(credentials_json), scopes=['https://www.googleapis.com/auth/analytics.readonly'])
    dates = [{'startDate': start.isoformat(), 'endDate': end.isoformat()}]
    def report(dimensions, metrics, limit=100):
        result = {'dateRanges': dates, 'dimensions':[{'name':n} for n in dimensions],
                  'metrics':[{'name':n} for n in metrics], 'limit':limit}
        if dimensions:
            result['orderBys'] = [{'metric':{'metricName':metrics[0]},'desc':True}]
        return result
    requests = [report([], ['activeUsers','sessions','screenPageViews']),
                report(['sessionSource','sessionCampaignName'], ['sessions','activeUsers']),
                report(['itemId','itemName'], ['itemsViewed','itemsAddedToCart'], 100),
                report(['eventName'], ['eventCount'], 100),
                report(['date'], ['activeUsers','screenPageViews'], 366)]
    # Batch requests use the read-only scope; no raw events or customer identifiers.
    with AuthorizedSession(credentials, refresh_timeout=5) as session:
        response = session.post(f'https://analyticsdata.googleapis.com/v1beta/properties/{property_id}:batchRunReports',
                                json={'requests':requests}, timeout=8)
        response.raise_for_status()
        reports = response.json()['reports']
    totals = _rows(reports[0])
    events = dict(_rows(reports[3]))
    return {'state':'connected','totals':totals[0] if totals else ['0','0','0'],
            'sources':_rows(reports[1]), 'products':_rows(reports[2]),
            'events':[(key,events.get(key,'0')) for key in ('view_item','add_to_cart','begin_checkout')],
            'daily':sorted(_rows(reports[4]), key=lambda row: row[0]),
            'as_of':timezone.now().isoformat()}


def reports(start, end):
    property_id = os.environ.get('RAYNOOR_GA_PROPERTY_ID','').strip()
    credentials_json = os.environ.get('RAYNOOR_GA_SERVICE_ACCOUNT_JSON','')
    if not re.fullmatch(r'\d{4,20}',property_id) or not credentials_json:
        return {'state':'not_configured'}
    key=f'rn:ga4:v1:{property_id}:{start}:{end}'
    cached=cache.get(key)
    if cached is not None: return cached
    try:
        data=_fetch(property_id,credentials_json,start,end)
    except ImportError:
        return {'state':'dependency_missing'}
    except Exception:
        # Do not leak auth errors, credentials, or external response bodies to UI.
        data={'state':'unavailable'}
        cache.set(key,data,60)
        return data
    cache.set(key,data,900)
    return data
