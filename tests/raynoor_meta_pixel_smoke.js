// Run: node tests/raynoor_meta_pixel_smoke.js
const vm=require('node:vm'), fs=require('node:fs'), assert=require('node:assert/strict');
const code=fs.readFileSync('static/js/raynoor_meta_pixel.js','utf8');
function run({consent='',url='https://raynoororganics.com/api/shop/',referrer='',purchase=null,cart=null,view=null}={}) {
  const els=Object.fromEntries(['rn-meta-config','rn-marketing-choice','rn-marketing-settings','rn-marketing-yes','rn-marketing-no'].map(k=>[k,{style:{},hidden:true}]));
  els['rn-meta-config'].dataset={pixelId:'1573218591308415'};
  if(purchase)els['rn-meta-purchase']={textContent:JSON.stringify(purchase)};
  if(cart)els['rn-meta-cart-event']={textContent:JSON.stringify(cart)};
  if(view)els['rn-view-item']={dataset:view};
  const added=[],cookies=new Map(consent?[['rn_marketing_consent',consent]]:[]), storage=new Map();
  const document={getElementById:k=>els[k],querySelectorAll:()=>[],createElement:()=>({}),head:{appendChild:x=>added.push(x)},referrer};
  Object.defineProperty(document,'cookie',{get:()=>[...cookies].map(x=>x.join('=')).join('; '),set:s=>{const [k,v]=s.split(';')[0].split('=');cookies.set(k,v);}});
  const window={},location=new URL(url);location.reload=()=>{};
  vm.runInNewContext(code,{window,document,location,URL,sessionStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)}});
  return {els,added,window,events:()=>Array.from(window.fbq?.queue||[],a=>Array.from(a))};
}
let x=run();assert.equal(x.added.length,0);assert.equal(x.els['rn-marketing-choice'].hidden,false);x.els['rn-marketing-yes'].onclick();assert.equal(x.added.length,1);assert.equal(x.events().filter(a=>a[1]==='PageView').length,1);x.els['rn-marketing-no'].onclick();assert(x.events().some(a=>a[0]==='consent'&&a[1]==='revoke'));
for(const opts of [{consent:'no'},{consent:'yes',url:'https://raynoororganics.com/api/shop/order/secret/'},{consent:'yes',url:'https://raynoororganics.com/api/shop/?phone=03001234567'},{consent:'yes',referrer:'https://raynoororganics.com/api/shop/order/secret/'},{consent:'yes',url:'https://localhost/api/shop/'}])assert.equal(run(opts).added.length,0);
x=run({consent:'yes',cart:{item_id:'ABC',price:500,quantity:2}});assert(x.events().some(a=>a[1]==='AddToCart'&&a[2].value===1000));
x=run({consent:'yes',url:'https://raynoororganics.com/api/shop/product/1/',view:{id:'ABC',price:'500'}});assert(x.events().some(a=>a[1]==='ViewContent'&&a[2].value===500));
x=run({consent:'yes',url:'https://raynoororganics.com/api/shop/order-confirmed/',purchase:{event_id:'rn-test',params:{currency:'PKR',value:1100}}});assert(x.events().some(a=>a[1]==='Purchase'&&a[3].eventID==='rn-test'));
console.log('Meta Pixel JS smoke checks passed');
