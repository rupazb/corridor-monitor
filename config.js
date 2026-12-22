// Site settings (see README, "Earth Engine sign-in").
//   eeClientId:      OAuth 2.0 client ID (type "Web application") whose authorised JavaScript origins include this site.
//                    Leave empty to hide the sign-in; the Earth Engine script + Load export route still works.
//   eeProject:       default Google Cloud project for visitors. Leave empty: each visitor uses their own project
//                    registered for Earth Engine (the app remembers it in their browser).
//   eeReadOnlyScope: true asks Google only for read-only Earth Engine access (milder consent screen). Test it once
//                    with your own account before switching it on for others.
//   osmStructures:   true asks OpenStreetMap (overpass-api.de) for bridges and tunnels along the road (only the road's
//                    bounding box is sent). false: no bridge or tunnel marking and no radar.
//   radar:           true fetches Sentinel-1 radar for roads with bridges or viaducts (Earth Engine sign-in route).
window.CM_CONFIG = {
  eeClientId: "1093525588705-gfhtj844v76li7lk7ctu6664ag205ika.apps.googleusercontent.com",
  eeProject: "",
  eeReadOnlyScope: false,
  osmStructures: true,
  radar: true
};
