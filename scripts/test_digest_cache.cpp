#include <android/log.h>
#include "../patches/arcaea-7.3.1-arm64/native/mod/digest_cache.h"
#include <cassert>
#include <cstdlib>
#include <cstdio>
#include <memory>

int main() {
    char tmp[]="/data/local/tmp/arc-md5-test-XXXXXX";
    assert(mkdtemp(tmp));
    std::string root=std::string(tmp)+"/files", dir=root+"/dl", file=dir+"/test";
    assert(!mkdir(root.c_str(),0700) && !mkdir(dir.c_str(),0700));
    auto put=[](const std::string& p,const char* data){
        auto f=fopen(p.c_str(),"wb");
        assert(f && fputs(data,f)>=0 && !fclose(f));
    };
    int calls=0;
    auto hash=[&]{++calls;return std::string(32,'a');};
    using arclight::DigestCache;
    put(file,"one");
    {DigestCache c;assert(c.compute(file,hash)==std::string(32,'a') && calls==1);}
    {DigestCache c;
     assert(c.compute(file,hash)==std::string(32,'a') && calls==1);
     struct stat st{};
     assert(stat(file.c_str(),&st)==0);
     timespec times[]={st.st_atim,st.st_mtim};
     usleep(20000);
     put(file,"two");
     assert(!utimensat(AT_FDCWD,file.c_str(),times,0));
     c.compute(file,hash);assert(calls==2);
     put(file+".new","tri");
     assert(!rename((file+".new").c_str(),file.c_str()));
     c.compute(file,hash);assert(calls==3);
     put(file,"four");c.compute(file,hash);assert(calls==4);
    }
    auto index=root+"/arclight-md5-v1.bin";
    FILE* bad=fopen(index.c_str(),"r+b");assert(bad);
    fputc(0xff,bad);fclose(bad);
    {DigestCache c;c.compute(file,hash);assert(calls==5);}
    {DigestCache c;c.compute(file,hash);assert(calls==5);
     assert(!unlink(file.c_str()));c.compute(file,hash);assert(calls==6);
     put(file,"new");
     c.compute(file,[&]{put(file,"changed");return std::string(32,'b');});
     c.compute(file,hash);assert(calls==7);}
    unlink(file.c_str());unlink(index.c_str());rmdir(dir.c_str());rmdir(root.c_str());rmdir(tmp);
    puts("Digest cache tests passed");
}
