package com.sentinel.vision.alerts;

import com.google.firebase.messaging.FirebaseMessagingService;
import com.google.firebase.messaging.RemoteMessage;

public class PushService extends FirebaseMessagingService {
    @Override public void onMessageReceived(RemoteMessage message) {
        dispatch(this, message);
    }
    static void dispatch(android.content.Context context, RemoteMessage message) {
        if (!MonitorNotifications.enabled(context)) return;
        RemoteMessage.Notification notification = message.getNotification();
        String title = notification != null ? notification.getTitle() : message.getData().get("title");
        String body = notification != null ? notification.getBody() : message.getData().get("body");
        if (notification == null && title == null && body == null) return;
        MonitorNotifications.show(context, title, body, message.getData().get("report_id"), false);
    }
}
