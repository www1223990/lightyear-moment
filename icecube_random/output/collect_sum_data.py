import numpy as np
#import pandas as pd
import datetime
import glob
import re
import json
import os, sys
import json2html

summaries = sorted(glob.glob('/data/ana/Supernova/Hitspool/SNALERT_201*/Summary/'))
outfile = '/data/ana/Supernova/Hitspool/Summaries/collect_sum_data_out.txt'
print summaries
print outfile

def extract_dates(summaries):
    alertids = [re.sub('/data/ana/Supernova/Hitspool/SNALERT_', '', i) for i in summaries]
    alertids = [re.sub('/Summary/','', i) for i in alertids]
    alertids_datetime = [datetime.datetime.strptime(alert, '%Y%m%d_%H%M%S') for alert in alertids]

    jsonsummaries = [f+'/sigsummary.json' for f in summaries]
    #print jsonsummaries
    sumdict = dict(zip(jsonsummaries, alertids_datetime))
    #print sumdict
    return sumdict


def extract_signi(sumdict):
    '''
    get the sndaq significance, hs dts_asym significance and the binning from the summary json files
    '''
    #check if we have new data in the DWH that is not represented on the webpage
    # the data list on the webpage is made from the outfile
    if os.path.isfile(outfile):
        with open(outfile, 'r') as f:
            for line in f:
                pass
            lastline = line
        print 'Last data point on HTML page::\n', line
    else:
        with open(outfile, 'w') as f:
            f.write('0Timestamp,SNDAQ Signi,HitSpool Signi,timebase,summary file name\n')
    print 'Last data point in DWH:\n', sumdict[sorted(sumdict.keys())[-1]]
    jsonfiles = sorted(sumdict.keys())
    #print jsonfiles
    for jf in jsonfiles:
        with open(jf, 'r') as f:
            results = json.load(f)
            sndaqsigni = results['basic']
            hspoolsigni = results['HS_DTS_asym']
            timebase = results['timebase']
            with open(outfile, 'a+') as of:
                of.write('%s,%.2f,%.2f,%.2f,%s\n'%(sumdict[jf], sndaqsigni, hspoolsigni, timebase, jf))
    print 'eliminate duplicated entries from that file'
    tempoutfile = re.sub('.txt', '_tmp.txt', outfile)
    os.system('sort '+outfile+' | uniq >> '+tempoutfile)
    os.system('mv -v ' + tempoutfile + ' ' + outfile)

def table_json2html(sumdict):
    '''
    extract json to html table for given snalert summary
    '''
    htmllist = []
    for k,v in sumdict.items():
        jsonfilename = k
        htmltablename = re.sub('.json','.html', jsonfilename)
        htmllist.append(htmltablename)
        #print 'filename for html table: ', htmltablename
        with open(jsonfilename, 'r') as f :
                results = json.load(f)

        with open(htmltablename, 'w') as f:
            f.write("<link rel=\"stylesheet\" href=\"https://maxcdn.bootstrapcdn.com/bootstrap/3.3.6/css/bootstrap.min.css\">\n")
            f.write("""
            <table class=\"table\">
            <thead>
              <tr>
                <th> Data Group (timebase: %s ms)</th>
                <th>Significance &xi;</th>
                <th>Error &Delta;&xi;</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>SNDAQ: basic scalers</td>
                <td>%.2f</td>
                <td> -- </td>
              </tr>
              <tr>
                <td>SNDAQ: trigger corrected</td>
                <td>%.2f</td>
                <td> -- </td>
              </tr>
              <tr>
                <td>HitSpool: deadtime with symmetrical TW</td>
                <td>%.2f</td>
                <td>%.2f</td>
              </tr>
              <tr>
                <td>HitSpool: deadtime with asymmetrical TW</td>
                <td>%.2f</td>
                <td>%.2f</td>
              </tr>
              <tr>
                <td>HitSpool: deadtime and trigger corrected with symmetrical TW</td>
                <td>%.2f</td>
                <td>%.2f</td>
              </tr>
              <tr>
                <td>HitSpool: deadtime and trigger corrected with asymmetrical TW</td>
                <td>%.2f</td>
                <td>%.2f</td>
              </tr>
              <tr>
                <td>HitSpool: deadtime, trigger and subtrigger corrected with symmetrical TW</td>
                <td>%.2f</td>
                <td>%.2f</td>
              </tr>
              <tr>
                <td>HitSpool: deadtime, trigger and subtrigger corrected with asymmetrical TW</td>
                <td>%.2f</td>
                <td>%.2f</td>
              </tr>
            </tbody>
          </table>

            """ %(results['timebase'],
                  results['basic'],
                  results['corr'],
                  results['HS_D_sym'],
                  results['ERR_HS_D_sym'],
                  results['HS_D_asym'],
                  results['ERR_HS_D_asym'],
                  results['HS_DT_sym'],
                  results['ERR_HS_DT_sym'],
                  results['HS_DT_asym'],
                  results['ERR_HS_DT_asym'],
                  results['HS_DTS_sym'],
                  results['ERR_HS_DTS_sym'],
                  results['HS_DTS_asym'],
                  results['ERR_HS_DTS_asym']))
            print htmllist
            return htmllist

if __name__ == '__main__':

    sumdict = extract_dates(summaries)
    extract_signi(sumdict)
    table_json2html(sumdict)



