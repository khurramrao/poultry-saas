/* Single opt-in UI for the existing analytics and advertising cookies. */
(function(){
  'use strict';
  const byId=id=>document.getElementById(id), box=byId('rn-cookie-banner');
  if(!box || !['raynoororganics.com','www.raynoororganics.com'].includes(location.hostname) || location.protocol!=='https:')return;
  const settings=byId('rn-cookie-settings'), options=byId('rn-cookie-options'), customize=byId('rn-cookie-customize'), analytics=byId('rn-cookie-analytics'), marketing=byId('rn-cookie-marketing');
  const hasMarketing=box.dataset.marketing==='1';
  const get=k=>{const c=document.cookie.split('; ').find(v=>v.startsWith(k+'='));return c?c.slice(k.length+1):'';};
  const set=(k,v,age,domain='')=>{document.cookie=k+'='+v+'; Path=/; SameSite=Lax; Secure; Max-Age='+age+(domain?'; Domain='+domain:'');};
  const clear=k=>{for(const domain of ['',location.hostname,'raynoororganics.com'])set(k,'',0,domain);};
  function show(expanded=false){analytics.checked=get('rn_analytics_consent')==='yes';if(marketing)marketing.checked=get('rn_marketing_consent')==='yes';box.hidden=false;options.hidden=!expanded;customize.setAttribute('aria-expanded',String(expanded));}
  function save(a,m){
    const revokeA=get('rn_analytics_consent')==='yes'&&!a, revokeM=hasMarketing&&get('rn_marketing_consent')==='yes'&&!m;
    set('rn_analytics_consent',a?'yes':'no',15552000);
    if(hasMarketing){set('rn_marketing_consent',m?'yes':'no',15552000);set('rn_meta_server_consent',m?'yes':'no',15552000);}
    if(!a){window['ga-disable-G-X0Z6Q37YN1']=true;for(const k of ['rn_utm_source','rn_utm_campaign',...document.cookie.split(';').map(c=>c.split('=')[0].trim()).filter(k=>k==='_ga'||k.startsWith('_ga_'))])clear(k);}
    if(hasMarketing&&!m)for(const k of ['_fbp','_fbc'])clear(k);
    box.hidden=true;options.hidden=true;customize.setAttribute('aria-expanded','false');
    document.dispatchEvent(new Event('rn:cookie-consent'));
    if(revokeA||revokeM)location.reload();
  }
  settings.hidden=false;settings.onclick=()=>show(true);
  customize.onclick=()=>{options.hidden=!options.hidden;customize.setAttribute('aria-expanded',String(!options.hidden));};
  byId('rn-cookie-accept').onclick=()=>save(true,true);
  byId('rn-cookie-reject').onclick=()=>save(false,false);
  byId('rn-cookie-save').onclick=()=>save(analytics.checked,Boolean(marketing?.checked));
  const known=v=>v==='yes'||v==='no';
  if(!known(get('rn_analytics_consent'))||(hasMarketing&&(!known(get('rn_marketing_consent'))||(get('rn_marketing_consent')==='yes'&&get('rn_meta_server_consent')!=='yes'))))show();
})();
