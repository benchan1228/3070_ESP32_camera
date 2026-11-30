package com.sentinel.vision.alerts;

import android.app.*;
import android.os.*;
import android.content.*;
import android.net.*;
import android.net.http.SslError;
import android.graphics.Color;
import android.view.*;
import android.webkit.*;
import android.webkit.CookieManager;
import android.widget.*;
import android.text.InputType;
import java.net.*;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;
import org.json.JSONObject;
import android.Manifest;
import android.content.pm.PackageManager;
import com.google.firebase.messaging.FirebaseMessaging;

public class MainActivity extends Activity {
 private WebView web;
 private LinearLayout offline;
 private TextView message,detail;
 private String origin="",user="",password="",downloadUrl="";
 private int generation=0,authAttempts=0;
 private boolean authVisible=false;
 private PermissionRequest microphoneRequest;
 private static final int FIRST_FAMILY_PHOTO_REQUEST=0x5400, LAST_FAMILY_PHOTO_REQUEST=0x5fff;
 private static final String[] FAMILY_PHOTO_TYPES={"image/jpeg","image/png","image/webp"};
 private ValueCallback<Uri[]> familyPhotoCallback;
 private int nextFamilyRequest=FIRST_FAMILY_PHOTO_REQUEST, familyPhotoRequest=-1;
 private boolean familyPickerMultiple;
 private boolean foreground=false;
 private boolean askingMicrophonePermission=false;
 private TextView alertStatus;
 private TextView demoStatus;
 private Button demoToggle;
 private PhoneShell shell;
 private String phoneDashboard="";
 private TextView serverPushStatus;
 private TextView backgroundCheckStatus;
 private Button demoWatchButton;
 private final Handler watchUi=new Handler(Looper.getMainLooper());
 private final Runnable refreshWatch=new Runnable(){
  public void run(){
   if(demoWatchButton==null)return;
   demoWatchButton.setText(DemoWatchService.running(MainActivity.this)?"Stop live watch":"Watch for 30 minutes");
   watchUi.postDelayed(this,2000);
  }
 };
 private int readinessRequest;
 private boolean subscribing;
 private ClassroomAlerts classroom;
 private int notificationChange=0;
 private String pendingReport="";
 private final ExecutorService network=Executors.newFixedThreadPool(2);
 private static final int GREEN=0xff142e30;
 private Button button(String text,int id){
  Button b=new Button(this);b.setText(text);b.setId(id);b.setAllCaps(false);
  b.setTextSize(14);b.setTextColor(PhoneShell.INK);b.setMinHeight(shell.dp(48));
  b.setBackgroundTintList(null);b.setBackground(shell.background(0xfff3f3f3));
  b.setPadding(shell.dp(12),shell.dp(6),shell.dp(12),shell.dp(6));
  return b;
 }
 @Override public void onCreate(Bundle state){
  super.onCreate(state);
  shell=new PhoneShell(this);
  LinearLayout root=new LinearLayout(this);root.setOrientation(LinearLayout.VERTICAL);root.setBackgroundColor(Color.WHITE);
  shell.fitSystemBars(root);
  root.addView(shell.toolbar(this::connect,this::showAlerts,this::showConnection));
  View rule=new View(this);rule.setBackgroundColor(0xffeeeeee);root.addView(rule,new LinearLayout.LayoutParams(-1,shell.dp(1)));
  try(InputStream in=getAssets().open("phone-dashboard.js");
      Scanner scanner=new Scanner(in,"UTF-8").useDelimiter("\\A")){
    if(scanner.hasNext())phoneDashboard=scanner.next();
  }catch(IOException ignored){}
  FrameLayout content=new FrameLayout(this);root.addView(content,new LinearLayout.LayoutParams(-1,0,1));
  web=new WebView(this);web.setId(1002);
  WebSettings settings=web.getSettings();settings.setJavaScriptEnabled(true);settings.setDomStorageEnabled(true);
  settings.setAllowFileAccess(false);settings.setAllowContentAccess(false);settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
  settings.setDefaultTextEncodingName("UTF-8");
  web.setWebViewClient(new WebViewClient(){
   @Override public void onPageStarted(WebView view,String url,android.graphics.Bitmap icon){cancelFamilyPhotos();denyMicrophone();}
   @Override public void onPageCommitVisible(WebView view,String url){applyPhoneDashboard(view,url);}
   @Override public void onPageFinished(WebView view,String url){
    if(!sameOrigin(url))return;
    applyPhoneDashboard(view,url);
    // Track microphone streams so leaving the app always stops recording.
    view.evaluateJavascript("(function(){if(!navigator.mediaDevices||window.__sentinelMicInstalled)return;window.__sentinelMicInstalled=true;window.__sentinelMicTracks=[];var original=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);navigator.mediaDevices.getUserMedia=function(c){return original(c).then(function(s){s.getTracks().forEach(function(t){window.__sentinelMicTracks.push(t)});return s})};window.__sentinelStopMic=function(){window.__sentinelMicTracks.forEach(function(t){t.stop()});window.__sentinelMicTracks=[]}})()",null);
    if(Uri.parse(url).getPath().equals("/")&&!pendingReport.isEmpty()){
      String report=pendingReport;pendingReport="";view.loadUrl(origin+"/?report="+report);
    }
   }
   @Override public boolean shouldOverrideUrlLoading(WebView view,WebResourceRequest request){
    String url=request.getUrl().toString();
    if(sameOrigin(url))return false;
    if(request.getUrl().getScheme().equals("https")||request.getUrl().getScheme().equals("http")){
     try{startActivity(new Intent(Intent.ACTION_VIEW,request.getUrl()));}catch(Exception ignored){}
    }
    return true;
   }
   @Override public void onReceivedError(WebView view,WebResourceRequest request,WebResourceError error){if(request.isForMainFrame())showOffline("Host not running or unreachable. Service unavailable.","Start the host and reconnect, or choose another host using Connection. A network or service failure can produce the same message.");}
   @Override public void onReceivedHttpError(WebView view,WebResourceRequest request,WebResourceResponse response){if(request.isForMainFrame()&&response.getStatusCode()>=400)showOffline("The host returned HTTP "+response.getStatusCode()+".","Check the host service or choose another host using Connection.");}
   @Override public void onReceivedSslError(WebView view,SslErrorHandler handler,SslError error){handler.cancel();showOffline("Secure connection failed.","The host certificate could not be verified. Use a valid HTTPS endpoint. Certificate validation remains enabled.");}
   @Override public void onReceivedHttpAuthRequest(WebView view,HttpAuthHandler handler,String host,String realm){
    if(!host.equals(Uri.parse(origin).getHost())){handler.cancel();return;}
    if(!password.isEmpty()&&authAttempts++==0){handler.proceed(user,password);return;}
    handler.cancel();password="";requestCredentials();
   }
  });
  web.setWebChromeClient(new WebChromeClient(){
   @Override public boolean onShowFileChooser(WebView view,ValueCallback<Uri[]> callback,FileChooserParams parameters){
    return chooseFamilyPhotos(view,callback,parameters);
   }
   @Override public void onPermissionRequest(PermissionRequest request){runOnUiThread(()->requestMicrophone(request));}
   @Override public void onPermissionRequestCanceled(PermissionRequest request){if(microphoneRequest==request)microphoneRequest=null;}
   @Override public boolean onConsoleMessage(ConsoleMessage message){
    if(message.messageLevel()==ConsoleMessage.MessageLevel.ERROR)android.util.Log.e("SentinelWeb",message.message()+" at line "+message.lineNumber());
    return true;
   }
  });
  web.setDownloadListener((url,agent,disposition,mime,length)->{
   if(!sameOrigin(url)){Toast.makeText(this,"Downloads must come from the connected host.",Toast.LENGTH_LONG).show();return;}
   downloadUrl=url;String type=(mime!=null&&(mime.startsWith("image/")||mime.startsWith("audio/")))?mime:"application/octet-stream";
   Intent i=new Intent(Intent.ACTION_CREATE_DOCUMENT);i.addCategory(Intent.CATEGORY_OPENABLE);i.setType(type);i.putExtra(Intent.EXTRA_TITLE,URLUtil.guessFileName(url,disposition,type));startActivityForResult(i,42);
  });
  content.addView(web,new FrameLayout.LayoutParams(-1,-1));
  offline=new LinearLayout(this);offline.setId(1003);offline.setOrientation(1);offline.setGravity(Gravity.CENTER);offline.setPadding(shell.dp(24),shell.dp(12),shell.dp(24),shell.dp(12));offline.setBackgroundColor(Color.WHITE);
  message=new TextView(this);message.setId(1004);message.setTextSize(23);message.setGravity(Gravity.CENTER);message.setTextColor(GREEN);offline.addView(message,new LinearLayout.LayoutParams(-1,-2));
  detail=new TextView(this);detail.setId(1005);detail.setTextSize(14);detail.setTextColor(0xff708080);detail.setGravity(Gravity.CENTER);detail.setPadding(0,22,0,25);offline.addView(detail);
  Button retry=button("Reconnect",1006);retry.setOnClickListener(v->connect());offline.addView(retry);
  Button change=button("Change host",1007);change.setOnClickListener(v->showConnection());offline.addView(change);
  content.addView(offline,new FrameLayout.LayoutParams(-1,-1));setContentView(root);
  String initial="";
  try(InputStream in=getAssets().open("server.txt");ByteArrayOutputStream bytes=new ByteArrayOutputStream()){byte[] b=new byte[1024];int n;while((n=in.read(b))!=-1)bytes.write(b,0,n);initial=bytes.toString("UTF-8").trim();}catch(Exception ignored){}
  origin=getPreferences(0).getString("server",initial);
  classroom=new ClassroomAlerts(this,getPreferences(0),this::setDemoStatus,this::open);
  MonitorNotifications.channel(this);
  MonitorNotifications.restoreBackgroundChecks(this);
  if(MonitorNotifications.enabled(this)&&MonitorNotifications.allowed(this))subscribeAlerts();
  readNotification(getIntent());
  connect();
 }
 private void applyPhoneDashboard(WebView view,String url){
  if(sameOrigin(url)&&"/".equals(Uri.parse(url).getPath())&&!phoneDashboard.isEmpty())view.evaluateJavascript(phoneDashboard,null);
 }
 private boolean sameOrigin(String value){
  try{
   URL a=new URL(origin),b=new URL(value);
   int aPort=a.getPort()<0?a.getDefaultPort():a.getPort();
   int bPort=b.getPort()<0?b.getDefaultPort():b.getPort();
   return b.getUserInfo()==null&&a.getProtocol().equalsIgnoreCase(b.getProtocol())&&a.getHost().equalsIgnoreCase(b.getHost())&&aPort==bPort;
  }catch(Exception error){return false;}
 }
 private String validate(String value)throws Exception{
  URL url=new URL(value.trim());
  if((!url.getProtocol().equals("https")&&!url.getProtocol().equals("http"))||url.getHost().isEmpty()||url.getUserInfo()!=null||(!url.getPath().isEmpty()&&!url.getPath().equals("/"))||url.getQuery()!=null||url.getRef()!=null)throw new Exception("Enter an HTTP(S) origin without a path or credentials.");
  return url.getProtocol()+"://"+url.getAuthority();
 }
 private void showConnection(){
  stopMicrophone();
  EditText input=new EditText(this);input.setId(1010);input.setSingleLine(true);input.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_URI);input.setText(origin);input.setHint("https://your-host.example");input.setPadding(24,12,24,12);
  LinearLayout form=new LinearLayout(this);form.setPadding(25,10,25,10);form.setOrientation(1);
  TextView help=new TextView(this);help.setText("Enter the backend HTTP(S) origin, not the SSH address. You can save a new host even while it is offline. HTTP is intended for trusted local networks; use HTTPS over the internet.");help.setPadding(8,0,8,14);form.addView(help);form.addView(input);
  AlertDialog dialog=new AlertDialog.Builder(this).setTitle("Host connection").setView(form).setNegativeButton("Cancel",null).setPositiveButton("Save & connect",null).create();
  dialog.setOnShowListener(v->dialog.getButton(-1).setOnClickListener(button->{try{String next=validate(input.getText().toString());if(!next.equals(origin)){user="";password="";}origin=next;getPreferences(0).edit().putString("server",origin).apply();dialog.dismiss();connect();}catch(Exception e){input.setError(e.getMessage());}}));dialog.show();
 }
 private void showOffline(String text,String extra){stopMicrophone();message.setText(text);detail.setText(extra);offline.setVisibility(View.VISIBLE);web.setVisibility(View.GONE);}
 private HttpURLConnection open(String address)throws Exception{
  HttpURLConnection c=(HttpURLConnection)new URL(address).openConnection();c.setConnectTimeout(8000);c.setReadTimeout(10000);c.setInstanceFollowRedirects(false);
  c.setRequestProperty("ngrok-skip-browser-warning","1");
  if(sameOrigin(address)){String cookie=CookieManager.getInstance().getCookie(address);if(cookie!=null)c.setRequestProperty("Cookie",cookie);}
  if(sameOrigin(address)&&!password.isEmpty())c.setRequestProperty("Authorization","Basic "+android.util.Base64.encodeToString((user+":"+password).getBytes("UTF-8"),android.util.Base64.NO_WRAP));
  return c;
 }
 private void connect(){
  if(classroom!=null)classroom.update(origin,foreground);
  stopMicrophone();int task=++generation;authAttempts=0;web.stopLoading();web.loadUrl("about:blank");
  if(origin.isEmpty()){showOffline("Choose your host.","The app is ready. Open Connection to enter your host's HTTP(S) address. This screen remains available when the host is not running.");return;}
  showOffline("Connecting to your host…",origin);
  final String selected=origin;
  network.execute(()->{int status=0;boolean valid=false;String reason="";
   try{HttpURLConnection c=open(selected+"/api/health");try{status=c.getResponseCode();if(status==200){ByteArrayOutputStream data=new ByteArrayOutputStream();try(InputStream in=c.getInputStream()){byte[] bytes=new byte[4096];int count,total=0;while((count=in.read(bytes))!=-1){total+=count;if(total>65536)throw new IOException("Response too large");data.write(bytes,0,count);}}valid="running".equals(new JSONObject(data.toString("UTF-8")).optString("server"));}}finally{c.disconnect();}}
   catch(Exception e){reason=e.getClass().getSimpleName();}
   final int code=status;final boolean ok=valid;final String error=reason;
   runOnUiThread(()->{if(task!=generation||isFinishing())return;if(code==401){requestCredentials();return;}if(ok){offline.setVisibility(View.GONE);web.setVisibility(View.VISIBLE);Map<String,String> headers=new HashMap<>();headers.put("ngrok-skip-browser-warning","1");web.loadUrl(selected+"/",headers);}else showOffline("Host not running or unreachable. Service unavailable.","Start the host and reconnect, or choose another host using Connection. "+(code==0?"Check your network connection. "+error:"The host returned HTTP "+code+" or an incompatible response."));});
  });
 }
 private void requestCredentials(){
  if(authVisible||isFinishing())return;authVisible=true;
  LinearLayout form=new LinearLayout(this);form.setOrientation(1);form.setPadding(30,10,30,10);
  TextView help=new TextView(this);help.setText("Enter the access credentials for this host. Your SSH password is not used. Credentials are kept in memory for this app session only.");form.addView(help);
  EditText name=new EditText(this);name.setId(1011);name.setHint("Username");name.setSingleLine();name.setText(user.isEmpty()?"sentinel":user);form.addView(name);
  EditText pass=new EditText(this);pass.setId(1012);pass.setHint("Access password");pass.setSingleLine();pass.setInputType(129);form.addView(pass);
  AlertDialog d=new AlertDialog.Builder(this).setTitle("Host access").setView(form).setNegativeButton("Cancel",(a,b)->showOffline("Host access is required.","Reconnect when you have the host access credentials, or choose another host.")).setPositiveButton("Connect",(a,b)->{user=name.getText().toString();password=pass.getText().toString();connect();}).create();d.setOnDismissListener(a->authVisible=false);d.show();
 }
 private boolean familyPage(WebView view){
  String url=view==null?null:view.getUrl();
  if(!sameOrigin(url))return false;
  String path=Uri.parse(url).getPath();
  return "/members".equals(path)||"/members/".equals(path);
 }
 private boolean chooseFamilyPhotos(WebView view,ValueCallback<Uri[]> callback,WebChromeClient.FileChooserParams parameters){
  int mode=parameters.getMode();
  boolean multiple=mode==WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE;
  if(!foreground||!view.isShown()||!familyPage(view)||(!multiple&&mode!=WebChromeClient.FileChooserParams.MODE_OPEN)){
   callback.onReceiveValue(null);
   Toast.makeText(this,"Open Family members on your connected dashboard to choose photos.",Toast.LENGTH_LONG).show();
   return true;
  }
  cancelFamilyPhotos();
  familyPhotoRequest=nextFamilyRequest;
  nextFamilyRequest=nextFamilyRequest==LAST_FAMILY_PHOTO_REQUEST?FIRST_FAMILY_PHOTO_REQUEST:nextFamilyRequest+1;
  familyPickerMultiple=multiple;
  familyPhotoCallback=callback;
  if(Build.VERSION.SDK_INT>=33){
   Intent gallery=new Intent(android.provider.MediaStore.ACTION_PICK_IMAGES).setType("image/*");
   if(multiple)gallery.putExtra(android.provider.MediaStore.EXTRA_PICK_IMAGES_MAX,Math.min(5,android.provider.MediaStore.getPickImagesMaxLimit()));
   try{
    startActivityForResult(gallery,familyPhotoRequest);
    return true;
   }catch(ActivityNotFoundException|SecurityException unavailable){
    // Devices without a working system photo picker can use the document picker.
   }
  }
  Intent picker=new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
    .setType("image/*").putExtra(Intent.EXTRA_MIME_TYPES,FAMILY_PHOTO_TYPES)
    .putExtra(Intent.EXTRA_ALLOW_MULTIPLE,multiple);
  try{
   startActivityForResult(picker,familyPhotoRequest);
  }catch(ActivityNotFoundException|SecurityException error){
   cancelFamilyPhotos();
   Toast.makeText(this,"No photo picker is available. Open Family members in Chrome to choose photos.",Toast.LENGTH_LONG).show();
  }
  return true;
 }
 private void cancelFamilyPhotos(){
  ValueCallback<Uri[]> callback=familyPhotoCallback;
  familyPhotoCallback=null;
  familyPhotoRequest=-1;
  if(callback!=null)callback.onReceiveValue(null);
 }
 private void finishFamilyPhotos(int request,int result,Intent data){
  if(request!=familyPhotoRequest||familyPhotoCallback==null)return;
  if(result!=RESULT_OK||data==null||!familyPage(web)){cancelFamilyPhotos();return;}
  ClipData clip=data.getClipData();
  int count=clip==null?(data.getData()==null?0:1):clip.getItemCount();
  if(count<1||count>5||(!familyPickerMultiple&&count>1)){
   cancelFamilyPhotos();
   if(count>1)Toast.makeText(this,"Choose up to five photos.",Toast.LENGTH_LONG).show();
   return;
  }
  LinkedHashSet<Uri> photos=new LinkedHashSet<>();
  for(int i=0;i<count;i++)photos.add(clip==null?data.getData():clip.getItemAt(i).getUri());
  network.execute(()->{
   String problem=null;
   try{
    for(Uri uri:photos)FamilyPhotoFiles.check(getContentResolver(),getPackageName(),uri);
   }catch(FamilyPhotoFiles.UnsupportedPhoto error){
    problem="Choose a JPEG, PNG or WebP image. For a high-efficiency HEIC photo, save a JPEG copy first.";
   }catch(IOException|SecurityException|IllegalArgumentException error){
    problem="Android could not read the selected photo. Download it to this device, then choose it again.";
   }
   final String feedback=problem;
   runOnUiThread(()->{
    if(request!=familyPhotoRequest||familyPhotoCallback==null)return;
    if(!familyPage(web)){cancelFamilyPhotos();return;}
    ValueCallback<Uri[]> callback=familyPhotoCallback;
    familyPhotoCallback=null;familyPhotoRequest=-1;
    callback.onReceiveValue(feedback==null?photos.toArray(new Uri[0]):null);
    if(feedback!=null)Toast.makeText(this,feedback,Toast.LENGTH_LONG).show();
   });
  });
 }
 @Override protected void onActivityResult(int request,int result,Intent data){super.onActivityResult(request,result,data);if(request>=FIRST_FAMILY_PHOTO_REQUEST&&request<=LAST_FAMILY_PHOTO_REQUEST){finishFamilyPhotos(request,result,data);return;}if(request!=42||result!=RESULT_OK||data==null)return;Uri destination=data.getData();String source=downloadUrl;
  network.execute(()->{boolean saved=false;try{if(!sameOrigin(source))throw new IOException("Host changed");HttpURLConnection c=open(source);try{if(c.getResponseCode()!=200)throw new IOException("Download failed");try(InputStream in=c.getInputStream();OutputStream out=getContentResolver().openOutputStream(destination)){byte[] b=new byte[8192];int n,total=0;while((n=in.read(b))!=-1){total+=n;if(total>20*1024*1024)throw new IOException("File too large");out.write(b,0,n);}}saved=true;}finally{c.disconnect();}}catch(Exception ignored){}final boolean success=saved;runOnUiThread(()->Toast.makeText(this,success?"File saved.":"File could not be saved. Check the host connection.",Toast.LENGTH_LONG).show());});
 }
 @Override public void onBackPressed(){if(web.getVisibility()==View.VISIBLE&&web.canGoBack())web.goBack();else super.onBackPressed();}
 private void status(String text){if(alertStatus!=null)alertStatus.setText(text);}
 private String phoneSubscriptionState(){
  if(!MonitorNotifications.allowed(this))return "Phone notifications are blocked. Open Android notification settings to allow them.";
  return MonitorNotifications.enabled(this)?"This phone is subscribed to cloud alerts.":"This phone is not subscribed to cloud alerts.";
 }
 private void updateChecksStatus(){
  if(backgroundCheckStatus!=null)backgroundCheckStatus.setText(MonitorNotifications.backgroundChecks(this)
      ?"Periodic checks are on. Android may take 15 minutes or longer to deliver an alert this way."
      :"Periodic background checks are off.");
 }
 static String serverAlertStatus(boolean ready,String lastDelivery){
  switch(lastDelivery){
   case "failed": return "The server could not send its latest camera alert. Use the live watch for new alerts.";
   case "expired": return "The latest camera alert expired before it could be sent. Use the live watch for new alerts.";
   case "retrying": return "The server is retrying its latest camera alert. Use the live watch for new alerts.";
  }
  if(!ready)return "Cloud messaging is unavailable on the server. You can use the live watch.";
  switch(lastDelivery){
   case "sent": return "Firebase accepted the server’s latest camera alert.";
   case "pending": return "The latest camera alert is waiting to be sent.";
   case "none": return "Cloud messaging is configured. The server has no delivery to report yet.";
   default: return "Cloud messaging is configured on the server.";
  }
 }
 private void checkPushServer(){
  if(serverPushStatus==null)return;
  final int ticket=++readinessRequest;
  final String selected=origin;
  if(!ClassroomAlerts.SCHOOL_ORIGIN.equalsIgnoreCase(selected)){
   serverPushStatus.setText("Cloud alerts use the EE3070 dashboard. Open Connection to change hosts.");return;
  }
  serverPushStatus.setText("Checking the school server…");
  network.execute(()->{
   String result;
   try{
    HttpURLConnection c=open(selected+"/api/push/status");
    try{
     if(c.getResponseCode()!=200)throw new IOException("Status unavailable");
     try(InputStream in=c.getInputStream();ByteArrayOutputStream buffer=new ByteArrayOutputStream()){
      byte[] chunk=new byte[2048];int n;
      while((n=in.read(chunk))!=-1){if(buffer.size()+n>65536)throw new IOException("Invalid status");buffer.write(chunk,0,n);}
      JSONObject status=new JSONObject(buffer.toString("UTF-8"));
      result=serverAlertStatus(status.optBoolean("monitor_push_ready",false),status.optString("monitor_last_delivery",""));
     }
    }finally{c.disconnect();}
   }catch(Exception e){result="Couldn’t check the school server.";}
   final String text=result;
   runOnUiThread(()->{if(ticket==readinessRequest&&serverPushStatus!=null&&!isDestroyed())serverPushStatus.setText(text);});
  });
 }
 private void setDemoStatus(String text){
  if(demoStatus!=null)demoStatus.setText(text);
  if(demoToggle!=null)demoToggle.setText(classroom.enabled()?"Stop in-app alerts":"Enable in-app alerts");
 }
 private void toggleDemo(){
  if(classroom.enabled()){classroom.enable(false,origin,foreground);return;}
  if(!ClassroomAlerts.SCHOOL_ORIGIN.equalsIgnoreCase(origin)){
   setDemoStatus("Open Connection and set the host to "+ClassroomAlerts.SCHOOL_ORIGIN+".");return;
  }
  if(Build.VERSION.SDK_INT>=33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)!=PackageManager.PERMISSION_GRANTED){
   requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS},3);return;
  }
  if(!MonitorNotifications.allowed(this)){setDemoStatus("Allow notifications in Android settings first.");return;}
  classroom.enable(true,origin,foreground);
 }
 private void showAlerts(){
  stopMicrophone();
  LinearLayout panel=new LinearLayout(this);panel.setOrientation(1);panel.setPadding(shell.dp(24),shell.dp(12),shell.dp(24),shell.dp(12));
  if(ClassroomAlerts.SCHOOL_ORIGIN.equalsIgnoreCase(origin)){
   addAlertHeading(panel,"Live camera alerts");
   addAlertDetail(panel,"Start before the next event. The app checks the dashboard every few seconds for new suspicious reports and classroom demos, even while your screen is locked.");
   demoWatchButton=button("Watch for 30 minutes",1035);
   demoWatchButton.setOnClickListener(v->{
    if(DemoWatchService.running(this)){DemoWatchService.stop(this);return;}
    if(Build.VERSION.SDK_INT>=33&&checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)!=PackageManager.PERMISSION_GRANTED){
     requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS},4);return;
    }
    startDemoWatch();
   });
   addAlertButton(panel,demoWatchButton);watchUi.removeCallbacks(refreshWatch);refreshWatch.run();
  }
  addAlertHeading(panel,"Background alerts");
  alertStatus=addAlertDetail(panel,phoneSubscriptionState());
  backgroundCheckStatus=addAlertDetail(panel,"");updateChecksStatus();
  serverPushStatus=addAlertDetail(panel,"Checking the school server…");
  Button enable=button("Enable photo alerts",1030);
  enable.setBackground(shell.background(PhoneShell.INK));enable.setTextColor(Color.WHITE);
  enable.setOnClickListener(v->{if(Build.VERSION.SDK_INT>=33&&checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS},1);else enableBackgroundAlerts();});
  addAlertButton(panel,enable);
  Button stop=button("Stop photo alerts",1031);stop.setOnClickListener(v->unsubscribeAlerts());addAlertButton(panel,stop);
  addAlertHeading(panel,"While the app is open");
  addAlertDetail(panel,"Receive new flagged reports and classroom alarm tests from the dashboard.");
  demoStatus=addAlertDetail(panel,"");
  demoToggle=button("Enable in-app alerts",1034);demoToggle.setOnClickListener(v->toggleDemo());addAlertButton(panel,demoToggle);
  setDemoStatus(classroom.statusText());
  addAlertHeading(panel,"Phone settings");
  Button test=button("Test this phone",1032);test.setOnClickListener(v->{if(!MonitorNotifications.allowed(this)){status("Allow notifications in Android settings first.");return;}MonitorNotifications.show(this,"Sentinel test","This phone can display notifications.",null,true);Toast.makeText(this,"Local test posted. Check the notification panel.",Toast.LENGTH_LONG).show();});addAlertButton(panel,test);
  Button settings=button("Android notification settings",1033);settings.setOnClickListener(v->startActivity(new Intent("android.settings.APP_NOTIFICATION_SETTINGS").putExtra("android.provider.extra.APP_PACKAGE",getPackageName())));addAlertButton(panel,settings);
  ScrollView scroll=new ScrollView(this);scroll.addView(panel);
  AlertDialog dialog=new AlertDialog.Builder(this).setTitle("Camera notifications").setView(scroll).setPositiveButton("Done",null).create();
  dialog.setOnDismissListener(v->{watchUi.removeCallbacks(refreshWatch);demoWatchButton=null;readinessRequest++;serverPushStatus=null;backgroundCheckStatus=null;demoStatus=null;demoToggle=null;alertStatus=null;});dialog.show();
  checkPushServer();
 }
 private void addAlertHeading(LinearLayout panel,String text){
  TextView label=new TextView(this);label.setText(text);label.setTextColor(PhoneShell.INK);label.setTextSize(16);
  label.setTypeface(android.graphics.Typeface.DEFAULT,android.graphics.Typeface.BOLD);
  label.setPadding(0,panel.getChildCount()==0?0:shell.dp(24),0,shell.dp(4));panel.addView(label);
 }
 private TextView addAlertDetail(LinearLayout panel,String text){
  TextView detail=new TextView(this);detail.setText(text);detail.setTextSize(14);detail.setTextColor(0xff535353);
  detail.setPadding(0,0,0,shell.dp(4));panel.addView(detail);return detail;
 }
 private void addAlertButton(LinearLayout panel,Button button){
  LinearLayout.LayoutParams layout=new LinearLayout.LayoutParams(-1,-2);
  layout.topMargin=shell.dp(5);panel.addView(button,layout);
 }
 private void enableBackgroundAlerts(){
  if(MonitorNotifications.allowed(this)){MonitorNotifications.setBackgroundChecks(this,true);updateChecksStatus();}
  subscribeAlerts();
 }
 private void startDemoWatch(){
  if(!ClassroomAlerts.SCHOOL_ORIGIN.equalsIgnoreCase(origin)||!MonitorNotifications.allowed(this)){
   Toast.makeText(this,"Allow notifications and connect to the school dashboard to start the watch.",Toast.LENGTH_LONG).show();return;
  }
  try{DemoWatchService.start(this);}
  catch(RuntimeException e){Toast.makeText(this,"Android could not start the watch. Keep the app open and try again.",Toast.LENGTH_LONG).show();}
 }
 private void subscribeAlerts(){
  if(!MonitorNotifications.allowed(this)){status("Notifications are blocked. Open Android notification settings to allow them.");return;}
  final int operation=++notificationChange;subscribing=true;status("Connecting to the notification service…");
  try{
   FirebaseMessaging.getInstance().setAutoInitEnabled(true);
   FirebaseMessaging.getInstance().subscribeToTopic(MonitorNotifications.TOPIC).addOnCompleteListener(task->{if(operation!=notificationChange||isDestroyed())return;subscribing=false;if(task.isSuccessful()){MonitorNotifications.setEnabled(this,true);status(phoneSubscriptionState());}else status("Cloud subscription failed. Check internet access and Google Play services, then retry.");});
  }catch(Exception e){subscribing=false;status("The cloud service is unavailable. Check Google Play services.");}
 }
 private void unsubscribeAlerts(){
  MonitorNotifications.setBackgroundChecks(this,false);updateChecksStatus();
  final int operation=++notificationChange;subscribing=true;status("Stopping cloud alerts…");
  try{FirebaseMessaging.getInstance().unsubscribeFromTopic(MonitorNotifications.TOPIC).addOnCompleteListener(task->{if(operation!=notificationChange||isDestroyed())return;subscribing=false;if(task.isSuccessful()){MonitorNotifications.setEnabled(this,false);getSystemService(NotificationManager.class).cancel(3070);status("Cloud alerts stopped.");}else status("Could not stop the cloud subscription. Reconnect and retry, or disable notifications in Android settings.");});}
  catch(Exception e){subscribing=false;status("Could not reach the cloud service. Retry when connected.");}
 }
 private void requestMicrophone(PermissionRequest request){
  if(!foreground||!sameOrigin(request.getOrigin().toString())||!"https".equals(request.getOrigin().getScheme())||!sameOrigin(web.getUrl())){request.deny();return;}
  boolean audio=false;for(String resource:request.getResources())if(resource.equals(PermissionRequest.RESOURCE_AUDIO_CAPTURE))audio=true;
  if(!audio){request.deny();return;}
  denyMicrophone();microphoneRequest=request;
  if(checkSelfPermission(Manifest.permission.RECORD_AUDIO)==PackageManager.PERMISSION_GRANTED){grantMicrophone();return;}
  askingMicrophonePermission=true;
  requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO},2);
 }
 private void grantMicrophone(){
  PermissionRequest request=microphoneRequest;microphoneRequest=null;
  if(request==null)return;
  if(foreground&&sameOrigin(request.getOrigin().toString())&&sameOrigin(web.getUrl()))request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});else request.deny();
 }
 private void denyMicrophone(){if(microphoneRequest!=null){microphoneRequest.deny();microphoneRequest=null;}}
 private void stopMicrophone(){denyMicrophone();if(web!=null)web.evaluateJavascript("if(window.__sentinelStopMic)window.__sentinelStopMic()",null);}
 @Override public void onRequestPermissionsResult(int code,String[] permissions,int[] results){
  super.onRequestPermissionsResult(code,permissions,results);
  boolean allowed=results.length>0&&results[0]==PackageManager.PERMISSION_GRANTED;
  if(code==1){if(allowed)enableBackgroundAlerts();else status("Notification permission was not granted. Open Android notification settings to allow it.");}
  if(code==2){askingMicrophonePermission=false;if(allowed){if(foreground)grantMicrophone();}else denyMicrophone();}
  if(code==3){if(allowed)classroom.enable(true,origin,foreground);else setDemoStatus("Notification permission was not granted. Enable it in Android settings to receive classroom alerts.");}
  if(code==4){if(allowed)startDemoWatch();else Toast.makeText(this,"Allow notifications in Android settings to start a demo watch.",Toast.LENGTH_LONG).show();}
 }
 private void readNotification(Intent intent){String report=intent.getStringExtra("report_id");pendingReport=report!=null&&report.matches("[a-f0-9]{64}")?report:"";}
 @Override protected void onNewIntent(Intent intent){super.onNewIntent(intent);setIntent(intent);readNotification(intent);if(intent.getBooleanExtra("from_notification",false))connect();}
 @Override protected void onResume(){super.onResume();foreground=true;if(classroom!=null)classroom.update(origin,true);if(web!=null)web.onResume();if(alertStatus!=null&&!subscribing){status(phoneSubscriptionState());updateChecksStatus();checkPushServer();}if(!askingMicrophonePermission&&microphoneRequest!=null&&checkSelfPermission(Manifest.permission.RECORD_AUDIO)==PackageManager.PERMISSION_GRANTED)grantMicrophone();}
 @Override protected void onPause(){foreground=false;if(classroom!=null)classroom.update(origin,false);if(askingMicrophonePermission){if(web!=null)web.evaluateJavascript("if(window.__sentinelStopMic)window.__sentinelStopMic()",null);}else stopMicrophone();if(web!=null)web.onPause();CookieManager.getInstance().flush();super.onPause();}
 @Override protected void onDestroy(){watchUi.removeCallbacks(refreshWatch);generation++;notificationChange++;if(classroom!=null)classroom.close();cancelFamilyPhotos();stopMicrophone();network.shutdownNow();if(web!=null)web.destroy();super.onDestroy();}
}
