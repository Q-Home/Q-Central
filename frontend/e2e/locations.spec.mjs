import {test,expect} from '@playwright/test';

async function setup(page,role='admin') {
  const sites=[{id:'gent',customer:'Q-Home',name:'Gent',address:'Teststraat 1, Gent, België',latitude:51.05,longitude:3.72}];
  const customers=[{name:'Q-Home',staging:false},{name:'NEW',staging:true}];
  const box={serial:'box',name:'Test Q-Box',customer:'NEW',site:null,status:'online',metrics:{},apps:[]};
  const errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.route('https://tile.openstreetmap.org/**',route=>route.fulfill({
    contentType:'image/png',body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64')}));
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url()),path=url.pathname,method=route.request().method();
    let data={};
    if(path==='/api/auth/config')data={provider:'local'};
    else if(path==='/api/auth/me')data={username:'test',role};
    else if(path==='/api/devices')data=[box];
    else if(path==='/api/monitoring/overview')data={devices:[box],totals:{devices:1,online:1}};
    else if(path==='/api/locations')data={customers,sites};
    else if(path.startsWith('/api/customers/')&&method==='PATCH') {
      const before=decodeURIComponent(path.slice('/api/customers/'.length)),after=route.request().postDataJSON().name;
      const customer=customers.find(row=>row.name===before);customer.name=after;
      for(const site of sites)if(site.customer===before)site.customer=after;
      if(box.customer===before)box.customer=after;
      data={name:after};
    }
    else if(path==='/api/sites'&&method==='POST') {
      data={...route.request().postDataJSON(),id:'new-site'};sites.push(data);
    } else if(path==='/api/devices/box/metadata')data=box;
    else if(path.endsWith('/location-suggestion'))data={suggestion:{
      source:'public_ip',ip:'8.8.8.8',city:'Brugge',country:'Belgium',
      latitude:51.2,longitude:3.2,observed_at:Math.floor(Date.now()/1000)}};
    else if(path==='/api/devices/box'&&method==='PATCH') {
      Object.assign(box,route.request().postDataJSON());data=box;
    } else if(path.endsWith('/assign')&&method==='POST') {
      const body=route.request().postDataJSON();Object.assign(box,{customer:body.customer,site:body.site});data=box;
    } else if(path==='/api/devices/add-command')data={install_command:'install example',serial:'new'};
    await route.fulfill({contentType:'application/json',body:JSON.stringify(data)});
  });
  return {sites,customers,box,errors};
}

test('sites page renders map and saves a physical address with an installer pin',async({page})=>{
  const {sites,errors}=await setup(page);
  await page.goto('/?tab=tenants');
  await expect(page.getByRole('heading',{name:'Klanten',exact:true})).toBeVisible();
  await expect(page.locator('.leaflet-container')).toHaveCount(1);
  await page.getByRole('button',{name:'Site aanmaken',exact:true}).first().click();
  await page.getByLabel('Sitenaam',{exact:true}).fill('Brugge');
  await page.getByLabel('Volledig fysiek adres',{exact:true}).fill('Teststraat 2, Brugge, België');
  await page.locator('.site-form .location-map').click({position:{x:200,y:200}});
  await expect(page.getByLabel('Breedtegraad',{exact:true})).not.toHaveValue('');
  await expect(page.getByLabel('Lengtegraad',{exact:true})).not.toHaveValue('');
  await page.getByLabel('Breedtegraad',{exact:true}).fill('51.2');
  await page.getByLabel('Lengtegraad',{exact:true}).fill('3.2');
  await page.getByRole('button',{name:'Site opslaan',exact:true}).click();
  await expect(page.getByRole('status').filter({hasText:'Site opgeslagen.'})).toBeVisible();
  expect(sites.at(-1)).toMatchObject({name:'Brugge',address:'Teststraat 2, Brugge, België',latitude:51.2,longitude:3.2});
  expect(errors).toEqual([]);
});

test('add and edit use customer and site selectors',async({page})=>{
  const {box,errors}=await setup(page);
  await page.goto('/');
  await page.getByRole('button',{name:'+ Add device',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:'Add device'});
  await expect(dialog.getByLabel('Klant',{exact:true})).toHaveJSProperty('tagName','SELECT');
  await dialog.getByLabel('Klant',{exact:true}).selectOption('Q-Home');
  await dialog.getByLabel('Site / fysiek adres',{exact:true}).selectOption('Gent');
  await dialog.getByRole('button',{name:'Annuleren',exact:true}).click();
  await page.getByRole('button',{name:'Toestel bewerken',exact:true}).click();
  const form=page.getByRole('form',{name:'Toestel bewerken'});
  await form.getByLabel('Klant',{exact:true}).selectOption('Q-Home');
  await form.getByLabel('Site / fysiek adres',{exact:true}).selectOption('Gent');
  await expect(form.getByText('Locatiesuggestie van de agent',{exact:true})).toBeVisible();
  await form.getByRole('button',{name:'Opslaan',exact:true}).click();
  await expect(page.getByText('Toestelgegevens opgeslagen.',{exact:true})).toBeVisible();
  expect(box.customer).toBe('Q-Home');expect(box.site).toBe('Gent');
  expect(errors).toEqual([]);
});

test('installer can assign from the QR page using only existing locations',async({page})=>{
  const {box,errors}=await setup(page,'installer');
  await page.goto('/assign?device=box');
  await expect(page.getByRole('heading',{name:'Q-Box toewijzen'})).toBeVisible();
  await page.getByLabel('Klant',{exact:true}).selectOption('Q-Home');
  await page.getByLabel('Site / fysiek adres',{exact:true}).selectOption('Gent');
  await page.getByRole('button',{name:'Toewijzen',exact:true}).click();
  await expect(page.getByRole('status')).toContainText('Q-Box toegewezen aan Q-Home · Gent.');
  expect(box.customer).toBe('Q-Home');
  expect(errors).toEqual([]);
});


test('map tiles send only the site origin under the production no-referrer header',async({page})=>{
  await setup(page);
  await page.route(url=>url.pathname==='/'&&url.searchParams.get('tab')==='tenants',async route=>{
    const response=await route.fetch();
    await route.fulfill({response,headers:{...response.headers(),'referrer-policy':'no-referrer'}});
  });
  const tileHeaders=[];
  await page.route('https://tile.openstreetmap.org/**',async route=>{
    tileHeaders.push(await route.request().allHeaders());
    await route.fulfill({contentType:'image/png',
      body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64')});
  });
  await page.goto('/?tab=tenants&device=private-site&token=must-not-leak');
  await expect(page.locator('.leaflet-tile').first()).toHaveAttribute('referrerpolicy','strict-origin-when-cross-origin');
  await expect.poll(()=>tileHeaders.length).toBeGreaterThan(0);
  for(const headers of tileHeaders)expect(headers.referer).toBe(new URL(page.url()).origin+'/');
});


test('customer panel edits Q-Home separately from the physical sites below',async({page})=>{
  const {sites,customers,box,errors}=await setup(page);
  box.customer='Q-Home';box.site='Gent';
  await page.goto('/?tab=tenants');
  await expect(page.getByRole('heading',{name:'Klanten',exact:true})).toBeVisible();
  await expect(page.getByRole('heading',{name:'Fysieke sites (1)',exact:true})).toBeVisible();
  await page.getByRole('article',{name:'Klant Q-Home',exact:true}).getByRole('button',{name:'Bewerken',exact:true}).click();
  await page.getByLabel('Klantnaam wijzigen',{exact:true}).fill('Q Home Belgium');
  await page.locator('.location-inline').getByRole('button',{name:'Opslaan',exact:true}).click();
  await expect(page.getByRole('status').filter({hasText:'Klant opgeslagen.'})).toBeVisible();
  await expect(page.getByRole('article',{name:'Klant Q Home Belgium',exact:true})).toContainText('1 devices');
  expect(customers.some(row=>row.name==='Q-Home')).toBe(false);
  expect(sites[0].customer).toBe('Q Home Belgium');
  expect(box.customer).toBe('Q Home Belgium');
  expect(errors).toEqual([]);
});
