open(IN,"tmp.dat") || die "Can't open tmp.dat\n";
open(OUT,">tmp.aml") || die "Can't open tmp.aml\n";
$hzd_v=$ARGV[0];
$lay=$ARGV[1];
$ftype=$ARGV[2];
$dir=substr($lay,0,3);
while(<IN>){
	s/\s+$//;
	$mesh{$_}=1;
}
print OUT "append tmp $ftype all\n";
foreach $key (sort(keys(%mesh))){
	$line=sprintf("&if [ exists ../%s/%s/m2_dir/%s/%s_%s -cov ] &then ../%s/%s/m2_dir/%s/%s_%s",$hzd_v,$dir,$key,$lay,$key,$hzd_v,$dir,$key,$lay,$key);
	print OUT "$line\n";
}
print OUT "end\n";
if($ftype eq 'point'){
	print OUT "build tmp point\n";
}
if($ftype eq 'line'){
	print OUT "build tmp line\n";
}
if($ftype eq 'poly'){
	print OUT "clean tmp # 0 0.0000001\n";
}
