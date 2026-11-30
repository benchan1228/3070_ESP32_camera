package com.sentinel.vision.alerts;

import android.content.ContentResolver;
import android.net.Uri;
import java.io.DataInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Arrays;
import java.util.Locale;

final class FamilyPhotoFiles {
    static final class UnsupportedPhoto extends IOException {}

    private FamilyPhotoFiles() {}

    static void check(ContentResolver resolver, String ownPackage, Uri uri) throws IOException {
        if (uri == null || !ContentResolver.SCHEME_CONTENT.equals(uri.getScheme()) || uri.getAuthority() == null)
            throw new IOException("Expected a document or photo picker URI");
        String authority = uri.getAuthority();
        authority = authority.substring(authority.lastIndexOf('@') + 1);
        if (authority.equals(ownPackage) || authority.startsWith(ownPackage + ".")) throw new UnsupportedPhoto();
        String type = resolver.getType(uri);
        type = type == null ? "" : type.split(";", 2)[0].trim().toLowerCase(Locale.ROOT);
        if (type.equals("image/jpg")) type = "image/jpeg";
        if (!type.isEmpty() && !type.equals("application/octet-stream") &&
                !Arrays.asList("image/jpeg", "image/png", "image/webp").contains(type)) throw new UnsupportedPhoto();
        byte[] header = new byte[12];
        try (InputStream input = resolver.openInputStream(uri)) {
            if (input == null) throw new IOException("Photo picker could not open the selection");
            new DataInputStream(input).readFully(header);
        }
        String format;
        if (header[0] == (byte) 0xff && header[1] == (byte) 0xd8 && header[2] == (byte) 0xff) format = "image/jpeg";
        else if (header[0] == (byte) 137 && header[1] == 'P' && header[2] == 'N' && header[3] == 'G' &&
                header[4] == 13 && header[5] == 10 && header[6] == 26 && header[7] == 10) format = "image/png";
        else if (header[0] == 'R' && header[1] == 'I' && header[2] == 'F' && header[3] == 'F' &&
                header[8] == 'W' && header[9] == 'E' && header[10] == 'B' && header[11] == 'P') format = "image/webp";
        else throw new UnsupportedPhoto();
        if (!type.isEmpty() && !type.equals("application/octet-stream") && !type.equals(format)) throw new UnsupportedPhoto();
    }
}
