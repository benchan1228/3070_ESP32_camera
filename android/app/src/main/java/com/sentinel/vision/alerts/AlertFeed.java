package com.sentinel.vision.alerts;

import android.content.Context;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpCookie;
import java.net.HttpURLConnection;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;

final class AlertFeed {
    static final String URL=ClassroomAlerts.SCHOOL_ORIGIN+"/api/push/monitor-feed";
    static final class Reply {
        final long serverTime;
        final JSONObject data;
        Reply(long serverTime,JSONObject data){this.serverTime=serverTime;this.data=data;}
    }
    static Reply read(Context context,HttpURLConnection http) throws Exception {
        try {
            http.setInstanceFollowRedirects(false);
            http.setUseCaches(false);
            http.setConnectTimeout(5000); http.setReadTimeout(5000);
            http.setRequestProperty("Accept","application/json");
            android.content.SharedPreferences p=context.getSharedPreferences("school_feed_session",0);
            if(http.getRequestProperty("Cookie")==null){
                String cookie=p.getString("cookie",null);
                if(cookie!=null)http.setRequestProperty("Cookie",cookie);
            }
            if(http.getResponseCode()!=200)throw new IOException("Camera feed unavailable");
            for(Map.Entry<String,List<String>> headers:http.getHeaderFields().entrySet()){
                if(!"Set-Cookie".equalsIgnoreCase(headers.getKey()))continue;
                for(String header:headers.getValue())for(HttpCookie c:HttpCookie.parse(header))
                    if("sentinel_session".equals(c.getName()))
                        p.edit().putString("cookie",c.getName()+"="+c.getValue()).apply();
            }
            try(InputStream in=http.getInputStream(); ByteArrayOutputStream out=new ByteArrayOutputStream()){
                byte[] buf=new byte[1024];int count;
                while((count=in.read(buf))!=-1){
                    if(out.size()+count>16384)throw new IOException("Oversize feed");
                    out.write(buf,0,count);
                }
                JSONObject data=new JSONObject(new String(out.toByteArray(),StandardCharsets.UTF_8));
                if(data.getLong("cursor")<0 || data.optJSONArray("reports")==null)throw new IOException("Invalid feed");
                return new Reply(http.getDate(),data);
            }
        }finally{http.disconnect();}
    }
    static void post(Context context,JSONObject data)throws Exception{
        JSONArray reports=data.getJSONArray("reports");
        for(int i=0;i<reports.length();i++){
            String id=reports.getJSONObject(i).getString("id");
            if(id.matches("[a-f0-9]{64}"))MonitorNotifications.show(context,"Camera alert",
                "Open Sentinel to review the flagged camera event.",id,false);
        }
    }
}
