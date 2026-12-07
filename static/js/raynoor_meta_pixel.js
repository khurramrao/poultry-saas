/* RayNoor: opt-in, explicit events only; deliberately no noscript beacon. */
(function () {
  'use strict';
  const config = document.getElementById('rn-meta-config');
  const box = document.getElementById('rn-marketing-choice');
  const prefs = document.getElementById('rn-marketing-settings');
  if (!config || !box || !prefs) return;
  const id = config.dataset.pixelId;
  const hosts = ['raynoororganics.com', 'www.raynoororganics.com'];
  const allowedPath = p => /^(?:\/|\/api\/shop\/(?:|product\/\d+\/|cart\/|checkout\/|order-confirmed\/))$/.test(p);
  function safeURL(url) {
    if (!hosts.includes(url.hostname) || !allowedPath(url.pathname)) return false;
    for (const [k,v] of url.searchParams) {
      if (k === 'fbclid' && /^[A-Za-z0-9_-]{1,500}$/.test(v)) continue;
      if (k === 'flash' && v === '1') continue;
      if (['utm_source','utm_medium','utm_campaign','utm_content','utm_term'].includes(k) && /^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/.test(v) && !/\d{7,}/.test(v)) continue;
      return false;
    }
    return !url.hash || url.hash === '#shop-products';
  }
  if (!hosts.includes(location.hostname) || location.protocol !== 'https:' || !/^\d{10,25}$/.test(id)) {prefs.style.display='none';return;}
  // Pixel observes its page URL and referrer. Fail closed on private/unknown same-site URLs.
  let safe = safeURL(new URL(location.href));
  try {const r = new URL(document.referrer); if (hosts.includes(r.hostname) && !safeURL(r)) safe=false;} catch (_) {}
  const get = k => {const x=document.cookie.split('; ').find(v=>v.startsWith(k+'='));return x?x.slice(k.length+1):'';};
  const set = (k,v,age,domain='') => {document.cookie=k+'='+v+'; Path=/; SameSite=Lax; Secure; Max-Age='+age+(domain?'; Domain='+domain:'');};
  let started=false;
  const json = name => {try {return JSON.parse(document.getElementById(name)?.textContent||'null');} catch (_) {return null;}};
  const item = el => ({id:el.dataset.id,quantity:Number(el.dataset.quantity||1),item_price:Number(el.dataset.price)});
  function params(items,value) {return {currency:'PKR',value,content_type:'product',content_ids:[...new Set(items.map(i=>i.id))],contents:items,num_items:items.reduce((n,i)=>n+i.quantity,0)};}
  function track(name,data,eventID) {if(started && get('rn_marketing_consent')==='yes') {if(eventID)window.fbq('track',name,data,{eventID});else window.fbq('track',name,data);}}
  function start() {
    if (started || !safe || get('rn_marketing_consent')!=='yes') return;
    started=true;
    if(!window.fbq){const n=window.fbq=function(){n.callMethod?n.callMethod.apply(n,arguments):n.queue.push(arguments);};window._fbq=n;n.push=n;n.loaded=true;n.version='2.0';n.queue=[];const t=document.createElement('script');t.async=true;t.src='https://connect.facebook.net/en_US/fbevents.js';t.referrerPolicy='no-referrer';document.head.appendChild(t);}
    window.fbq('consent','grant');window.fbq('set','autoConfig',false,id);window.fbq('init',id);
    track('PageView',{});
    const v=document.getElementById('rn-view-item');if(v){const i=item(v);track('ViewContent',params([i],i.item_price));}
    const a=json('rn-meta-cart-event');if(a){const i={id:a.item_id,quantity:a.quantity,item_price:a.price};track('AddToCart',params([i],i.item_price*i.quantity));}
    const c=document.getElementById('rn-meta-checkout');if(c){let fired=false;document.querySelectorAll('a.rnc-cta').forEach(link=>link.addEventListener('click',()=>{if(fired)return;fired=true;const items=[...c.children].map(item);if(items.length)track('InitiateCheckout',params(items,Number(c.dataset.value)));}));}
    const p=json('rn-meta-purchase');if(p && p.event_id && p.params){let fresh=true;try{const key='rn_meta_sent_'+p.event_id;fresh=!sessionStorage.getItem(key);if(fresh)sessionStorage.setItem(key,'1');}catch(_){}if(fresh)track('Purchase',p.params,p.event_id);}
  }
  prefs.onclick=()=>{box.hidden=false;};
  document.getElementById('rn-marketing-yes').onclick=()=>{set('rn_marketing_consent','yes',15552000);box.hidden=true;start();};
  document.getElementById('rn-marketing-no').onclick=()=>{set('rn_marketing_consent','no',15552000);if(started)window.fbq('consent','revoke');for(const k of ['_fbp','_fbc']){set(k,'',0);set(k,'',0,location.hostname);set(k,'',0,'raynoororganics.com');}box.hidden=true;if(started)location.reload();};
  if(get('rn_marketing_consent')==='yes')start();else if(get('rn_marketing_consent')!=='no' && safe)box.hidden=false;
})();
